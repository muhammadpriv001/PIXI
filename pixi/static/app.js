/* PIXI - holographic desktop companion front end */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

const S = {
  token: sessionStorage.getItem("pixi_token") || "",
  partial: "",
  personaId: null,
  personas: [],
  managerId: null,
  tasks: [],
  wsRoam: {},
  wsFrame: 0,
  wsWalkTimer: null,
  wsRoamTimer: null,
  pending: {},
  typingNodes: {},
  speechQueue: [],
  speechBusy: false,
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
  weatherTemp: null,
  weatherCode: null,
  weatherPromise: null,
  startupGreetingSeq: 0,
  inputSeq: 0,
  hubRot: { x: 56, z: -42, zoom: 1 },
  hubDragging: null,
  ob: { step: 1, faceShots: [], faceUploaded: false, voiceReady: false, busy: false },
  avatars: [],
  laptopVoices: [],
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

const VOICE_TONES = [
  { id: "natural", label: "Natural", description: "Clear, uncoloured voice" },
  { id: "warm", label: "Warm", description: "Fuller lows, softer highs" },
  { id: "soft", label: "Soft", description: "Gentle, rounded and calm" },
  { id: "bright", label: "Bright", description: "Lively presence and clarity" },
  { id: "crisp", label: "Crisp", description: "Sharp, precise and direct" },
];

const VOICE_PRESETS = [
  { id: "balanced", label: "Balanced", tone: "natural", pitch: 0, description: "Clear and even" },
  { id: "warm", label: "Warm", tone: "warm", pitch: -3, description: "Cozy and close" },
  { id: "soft", label: "Soft", tone: "soft", pitch: -6, description: "Gentle and calm" },
  { id: "deep", label: "Deep", tone: "warm", pitch: -10, description: "Low and steady" },
  { id: "bright", label: "Bright", tone: "bright", pitch: 8, description: "Lively and clear" },
  { id: "playful", label: "Playful", tone: "bright", pitch: 10, description: "Light and fun" },
  { id: "energetic", label: "Energetic", tone: "bright", pitch: 14, description: "Upbeat and bold" },
  { id: "crisp", label: "Crisp", tone: "crisp", pitch: 3, description: "Sharp and precise" },
];

const VOICE_TONE_DEFAULTS = {
  pixi:  { tone: "warm", pitch: 4 },
  atlas: { tone: "crisp", pitch: -3 },
  nova:  { tone: "bright", pitch: 10 },
  kai:   { tone: "natural", pitch: -4 },
  mira:  { tone: "soft", pitch: -3 },
  vega:  { tone: "bright", pitch: 6 },
  ember: { tone: "bright", pitch: 9 },
  sage:  { tone: "natural", pitch: -2 },
};
const VOICE_PITCH_MIN = -24;
const VOICE_PITCH_MAX = 24;

function clampVoicePitch(v) {
  const n = Number(v);
  if (!Number.isFinite(n)) return 0;
  return Math.max(VOICE_PITCH_MIN, Math.min(VOICE_PITCH_MAX, Math.round(n)));
}
function clampBrowserPitch(v) {
  const n = Number(v);
  if (!Number.isFinite(n)) return 1;
  return Math.max(0.55, Math.min(1.8, Math.round(n * 1000) / 1000));
}
function normalizeVoiceTone(tone) {
  const raw = String(tone || "").trim().toLowerCase();
  if (!raw) return "";
  return VOICE_TONES.some(t => t.id === raw) ? raw : "natural";
}
function voiceDefaultsFor(voiceId) {
  const id = String(voiceId || "").trim().toLowerCase();
  const d = VOICE_TONE_DEFAULTS[id];
  return d ? { tone: d.tone, pitch: d.pitch } : { tone: "natural", pitch: 0 };
}
function personaPitchValue(persona) {
  if (!persona) return null;
  const raw = persona.voice_pitch;
  if (raw === null || raw === undefined || String(raw).trim() === "") return null;
  const n = Number(raw);
  return Number.isFinite(n) ? clampVoicePitch(n) : null;
}

function laptopVoiceProfile(v) {
  const rawId = String(v.id || "");
  const source = v.source || (rawId.startsWith("sapi:") ? "sapi" : rawId.startsWith("browser:") ? "browser" : "onecore");
  const name = String(v.name || rawId.replace(/^[^:]+:/, ""));
  return {
    id: rawId,
    label: v.label || name,
    kind: source === "sapi" ? "sapi" : "browser",
    gender: String(v.gender || "").toLowerCase(),
    locale: v.culture || "",
    browserName: name,
    hint: [name.toLowerCase()],
    rate: 1, pitch: 1, volume: 1,
  };
}

function allLaptopVoices() {
  const out = (S.laptopVoices || []).map(v => ({ ...v }));
  const seen = new Set(out.map(v => String(v.name || "").toLowerCase()));
  const browserVoices = window.speechSynthesis ? window.speechSynthesis.getVoices() : [];
  for (const v of browserVoices) {
    const name = v.name || "";
    if (!name || seen.has(name.toLowerCase())) continue;
    seen.add(name.toLowerCase());
    let gender = "";
    if (/(zira|hazel|susan|aria|jenny|sonia|female|eva|michelle)/i.test(name)) gender = "female";
    else if (/(david|mark|george|guy|ryan|thomas|christopher|male|roger|eric)/i.test(name)) gender = "male";
    out.push({
      id: `browser:${name}`, name,
      label: `${name}${v.lang ? " - " + v.lang : ""}`,
      gender, culture: v.lang || "", source: "browser",
    });
  }
  return out;
}

function voiceProfileFor(persona) {
  const rawId = String(persona?.voice_id || persona?.id || "pixi");
  const id = rawId.toLowerCase();
  const cat = VOICE_CATALOG.find(v => v.id === id);
  let base = null;
  if (cat) base = { ...cat };
  if (!base) {
    let lap = (S.laptopVoices || []).find(v => String(v.id).toLowerCase() === id);
    if (!lap && id.startsWith("browser:")) {
      const name = rawId.slice(8);
      const bv = (window.speechSynthesis ? window.speechSynthesis.getVoices() : []).find(v => v.name === name);
      lap = { id: rawId, name, label: name, gender: "", culture: bv?.lang || "", source: "browser" };
    }
    if (!lap && id.startsWith("sapi:")) {
      const name = rawId.slice(5);
      lap = {
        id: rawId, name, label: name,
        gender: /zira|hazel|susan/i.test(name) ? "female" : "",
        culture: /hazel|george|susan/i.test(name) ? "en-GB" : "en-US",
        source: "sapi",
      };
    }
    base = lap ? laptopVoiceProfile(lap) : { ...VOICE_CATALOG[0] };
  }
  const defaults = voiceDefaultsFor(base.id || id);
  const tone = normalizeVoiceTone(persona?.voice_tone) || normalizeVoiceTone(defaults.tone) || "natural";
  const savedPitch = personaPitchValue(persona);
  const pitchHz = savedPitch !== null ? savedPitch : clampVoicePitch(defaults.pitch);
  const browserPitch = clampBrowserPitch(1 + pitchHz / 100);
  base.tone = tone;
  base.voice_tone = tone;
  base.voice_pitch = pitchHz;
  base.pitch_hz = pitchHz;
  base.pitch = browserPitch;
  base.browser_pitch = browserPitch;
  if (!Number.isFinite(Number(base.rate))) base.rate = 1;
  return base;
}

function pickBrowserVoice(profile) {
  const voices = window.speechSynthesis ? window.speechSynthesis.getVoices() : [];
  if (!voices.length) return null;
  if (profile.browserName) {
    const wanted = profile.browserName.toLowerCase();
    const exact = voices.find(v => (v.name || "").toLowerCase() === wanted);
    if (exact) return exact;
    if (profile.kind === "browser") {
      const loose = voices.find(v => (v.name || "").toLowerCase().includes(wanted) || wanted.includes((v.name || "").toLowerCase()));
      if (loose) return loose;
    }
  }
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

function voiceOptionsHTML(selectedId) {
  const sel = String(selectedId || "").toLowerCase();
  const ids = new Set();
  const catHtml = VOICE_CATALOG.map(v => {
    ids.add(v.id);
    return `<option value="${escapeHtml(v.id)}" ${v.id === sel ? "selected" : ""}>${escapeHtml(v.label)}</option>`;
  }).join("");
  const laptops = allLaptopVoices();
  const lapHtml = laptops.map(v => {
    const id = String(v.id);
    ids.add(id.toLowerCase());
    return `<option value="${escapeHtml(id)}" ${id.toLowerCase() === sel ? "selected" : ""}>${escapeHtml(v.label || v.name || id)}</option>`;
  }).join("");
  let html = `<optgroup label="Character voices">${catHtml}</optgroup>`;
  if (lapHtml) html += `<optgroup label="Voices on this laptop (${laptops.length})">${lapHtml}</optgroup>`;
  if (sel && !ids.has(sel)) {
    html = `<option value="${escapeHtml(selectedId)}" selected>${escapeHtml(selectedId)}</option>` + html;
  }
  return html;
}

function fillVoiceSelect(selectId, selectedId) {
  const el = document.getElementById(selectId);
  if (!el) return;
  const wanted = selectedId || el.value || "pixi";
  el.innerHTML = voiceOptionsHTML(wanted);
}

function refreshVoiceSelects() {
  ["p-voice", "ob-voice"].forEach(id => {
    const el = document.getElementById(id);
    if (el) fillVoiceSelect(id, el.value || "pixi");
  });
}

async function loadLaptopVoices() {
  try {
    const r = await api("/api/voices");
    S.laptopVoices = Array.isArray(r.voices) ? r.voices : [];
  } catch { /* browser voices still populate the list */ }
  refreshVoiceSelects();
}

function playVoiceDemo(voiceId, extra = null) {
  if (!voiceId) return;
  stopSpeech();
  const override = { voice_id: voiceId };
  if (extra && typeof extra === "object") Object.assign(override, extra);
  speak("Hi! This is how my voice sounds. Nice to meet you.", override, { force: true });
}

function fillVoiceShapingControls(prefix) {
  const toneSel = document.getElementById(`${prefix}-tone`);
  if (toneSel && !toneSel.options.length) {
    toneSel.innerHTML = VOICE_TONES.map(t =>
      `<option value="${escapeHtml(t.id)}">${escapeHtml(t.label)}</option>`).join("");
  }
  const presetsEl = document.getElementById(`${prefix}-voice-presets`);
  if (presetsEl && !presetsEl.children.length) {
    presetsEl.innerHTML = VOICE_PRESETS.map(p =>
      `<button type="button" class="voice-preset-btn" data-preset="${escapeHtml(p.id)}" ` +
      `data-tone="${escapeHtml(p.tone)}" data-pitch="${p.pitch}" ` +
      `title="${escapeHtml(p.description || p.label)}">${escapeHtml(p.label)}</button>`).join("");
  }
}

function syncVoiceShapingUI(prefix) {
  const toneSel = document.getElementById(`${prefix}-tone`);
  const pitchEl = document.getElementById(`${prefix}-pitch`);
  const label = document.getElementById(`${prefix}-pitch-value`);
  const desc = document.getElementById(`${prefix}-tone-desc`);
  const tone = toneSel?.value || "natural";
  const pitch = clampVoicePitch(pitchEl?.value ?? 0);
  if (pitchEl) pitchEl.value = String(pitch);
  if (label) label.textContent = `${pitch > 0 ? "+" : ""}${pitch} Hz`;
  const t = VOICE_TONES.find(x => x.id === tone) || VOICE_TONES[0];
  if (desc) desc.textContent = t.description || "";
  document.querySelectorAll(`#${prefix}-voice-presets .voice-preset-btn`).forEach(btn => {
    const active = btn.dataset.tone === tone && Number(btn.dataset.pitch) === pitch;
    btn.classList.toggle("active", active);
  });
}

function setVoiceShaping(prefix, tone, pitch) {
  fillVoiceShapingControls(prefix);
  const toneSel = document.getElementById(`${prefix}-tone`);
  const pitchEl = document.getElementById(`${prefix}-pitch`);
  const normalized = normalizeVoiceTone(tone) || "natural";
  if (toneSel) toneSel.value = normalized;
  if (pitchEl) pitchEl.value = String(clampVoicePitch(pitch ?? 0));
  syncVoiceShapingUI(prefix);
}

function getVoiceShaping(prefix) {
  const tone = normalizeVoiceTone(document.getElementById(`${prefix}-tone`)?.value) || "natural";
  const pitch = clampVoicePitch(document.getElementById(`${prefix}-pitch`)?.value ?? 0);
  return { tone, pitch };
}

function initVoiceShaping(prefix) {
  fillVoiceShapingControls(prefix);
  syncVoiceShapingUI(prefix);
  const root = document.getElementById(`${prefix}-voice-shaping`);
  if (!root || root.dataset.wired) return;
  root.dataset.wired = "1";
  root.addEventListener("click", (e) => {
    const btn = e.target.closest(".voice-preset-btn");
    if (!btn) return;
    setVoiceShaping(prefix, btn.dataset.tone, Number(btn.dataset.pitch || 0));
  });
  document.getElementById(`${prefix}-tone`)?.addEventListener("change", () => syncVoiceShapingUI(prefix));
  document.getElementById(`${prefix}-pitch`)?.addEventListener("input", () => syncVoiceShapingUI(prefix));
  document.getElementById(`${prefix}-voice-preview`)?.addEventListener("click", () => {
    const shaping = getVoiceShaping(prefix);
    playVoiceDemo(document.getElementById(`${prefix}-voice`)?.value || "pixi", {
      voice_tone: shaping.tone, voice_pitch: shaping.pitch,
    });
  });
}


const LANG_LOCALE = { auto: "en-US", en: "en-US", "en-us": "en-US", "en-gb": "en-GB", "en-in": "en-IN", hi: "hi-IN", ur: "ur-PK", roman: "en-IN" };
const MAX_RECORD_MS = 120000;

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
function notifyAutomationInterrupt() {
  try {
    api("/api/automation/interrupt", { method: "POST" }).catch(() => {});
  } catch { /* ignore */ }
}

let _desktopModeWanted = null;
let _desktopModeReport = Promise.resolve();
function reportDesktopMode(active) {
  _desktopModeWanted = !!active;
  _desktopModeReport = _desktopModeReport.then(async () => {
    const want = _desktopModeWanted;
    try {
      await api("/api/automation/desktop-mode", {
        method: "POST",
        body: JSON.stringify({ active: want }),
      });
    } catch { /* ignore */ }
  });
}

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
    let timer = null;
    const finish = async () => {
      if (timer) clearTimeout(timer);
      window.removeEventListener("pointerup", finish);
      window.removeEventListener("pointercancel", finish);
      const elapsed = Date.now() - started;
      if (elapsed < 500) await new Promise(r => setTimeout(r, 500 - elapsed));
      const blob = await stopRecording(rec);
      S.busy = false;
      resolve(blob);
    };
    timer = setTimeout(finish, MAX_RECORD_MS);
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
    let timer = null;
    const stop = async () => {
      if (!S.micStop) return;
      S.micStop = null;
      if (timer) clearTimeout(timer);
      const elapsed = Date.now() - started;
      if (elapsed < 400) await new Promise(r => setTimeout(r, 400 - elapsed));
      const blob = await stopRecording(rec);
      S.busy = false;
      resolve(blob);
    };
    S.micStop = stop;
    timer = setTimeout(stop, MAX_RECORD_MS);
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
  // Automatic detection must not be forced into one browser locale; let the
  // server-side multilingual transcription handle auto mode instead.
  const langCode = String(S.lang || "auto").toLowerCase();
  if (!langCode || langCode === "auto") return null;
  const rec = new SR();
  rec.lang = LANG_LOCALE[langCode] || "en-US";
  rec.interimResults = true;
  rec.continuous = true;
  let finalText = "";
  const finalConfidence = [];
  rec.onresult = (e) => {
    let interim = "";
    for (let i = e.resultIndex; i < e.results.length; i++) {
      const t = e.results[i][0].transcript;
      if (e.results[i].isFinal) {
        finalText += t + " ";
        const c = Number(e.results[i][0].confidence);
        if (Number.isFinite(c) && c > 0 && c <= 1) finalConfidence.push(c);
      } else {
        interim += t;
      }
    }
    if (interim.trim()) setTicker(`"${interim.trim()}"`);
  };
  rec.onerror = () => {};
  try { rec.start(); } catch { return null; }
  return {
    stop: () => { try { rec.stop(); } catch { /* noop */ } },
    text: () => finalText.trim(),
    confidence: () => finalConfidence.length
      ? finalConfidence.reduce((a, b) => a + b, 0) / finalConfidence.length
      : null,
  };
}

/* ------------------------------------------------------------------ */
/* tts */
/* ------------------------------------------------------------------ */
function setSpeaking(on) {
  document.body.classList.toggle("speaking", on);
  $("#ob-speaking")?.classList.toggle("on", on);
}

let _speechFinish = null;
let _speechCleanup = null;
let _pendingSpeak = null;

function stopSpeech() {
  S.ttsToken++;
  S.speechQueue = [];
  _pendingSpeak = null;
  if (S._ttsFetchCtrl) { try { S._ttsFetchCtrl.abort(); } catch { /* noop */ } S._ttsFetchCtrl = null; }
  const cleanup = _speechCleanup;
  _speechCleanup = null;
  try { cleanup?.(); } catch { /* noop */ }
  // Stop the active audio element BEFORE resolving the speech promise.  The
  // old order let finish() null S.ttsAudio first, so the greeting kept playing
  // even after the user typed/sent another command.
  const audio = S.ttsAudio || null;
  S.ttsAudio = null;
  if (audio) {
    try { audio.onended = null; audio.onerror = null; audio.onpause = null; } catch { /* noop */ }
    try { audio.pause(); } catch { /* noop */ }
    try { audio.currentTime = 0; } catch { /* noop */ }
    try { audio.src = ""; } catch { /* noop */ }
    const url = audio.dataset?.url;
    if (url) { try { URL.revokeObjectURL(url); } catch { /* noop */ } }
  }
  const finish = _speechFinish;
  _speechFinish = null;
  try { finish?.(); } catch { /* noop */ }
  if (window.speechSynthesis) {
    try { window.speechSynthesis.cancel(); } catch { /* noop */ }
  }
  setSpeaking(false);
}

// The moment the user starts typing or talking, silence any current greeting
// or reply and cancel a greeting that is still loading its audio/text.
function bargeInSpeech() {
  S.inputSeq++;
  if (S.speechBusy || S.ttsAudio || (S.speechQueue && S.speechQueue.length)
      || _pendingSpeak || _speechFinish || _speechCleanup || S._ttsFetchCtrl
      || document.body.classList.contains("speaking")) {
    stopSpeech();
  }
}

function normalizeSpeechText(text) {
  return String(text)
    .replace(/\bPIXI\b/g, "Piksee")
    .replace(/\bPixi\b/g, "Piksee")
    .replace(/\bMira\b/g, "Meera")
    .replace(/\bmira\b/g, "Meera");
}

function cleanSpeechMarkdown(text) {
  return String(text || "")
    .replace(/```[\s\S]*?```|~~~[\s\S]*?~~~/g, " ")
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, "")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/https?:\/\/\S+|www\.\S+/gi, "")
    .replace(/<[^>]+>/g, " ")
    .replace(/`([^`]*)`/g, "$1")
    .replace(/^\s{0,3}#{1,6}\s*/gm, "")
    .replace(/^\s{0,3}(?:[-*+•]|\d{1,3}[.)])\s+/gm, "")
    .replace(/\|/g, ", ")
    .replace(/(\*\*|__|~~|(?<!\w)[*_](?=\S)|(?<=\S)[*_](?!\w))/g, "")
    .replace(/\u2014|\u2013/g, ", ")
    .replace(/[\u{1F000}-\u{1FAFF}\u2600-\u27BF\uFE0F\u200D]+/gu, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function splitSpeechChunks(text, maxChars = 180) {
  const s = String(text || "").trim();
  if (!s) return [];
  const parts = s.match(/[^.!?۔؟\n]+(?:[.!?۔؟]+["')\]]*)?\s*/g) || [s];
  const sentences = [];
  const abbrev = /^(?:mr|mrs|ms|dr|prof|sr|jr|st|vs|etc|no|fig|approx|dept|est|inc|ltd|co|e\.g|i\.e|a\.m|p\.m|u\.s|u\.k)\.$/i;
  for (let i = 0; i < parts.length; i++) {
    let part = parts[i].trim();
    if (!part) continue;
    if (abbrev.test(part) && i + 1 < parts.length) {
      parts[i + 1] = part + " " + parts[i + 1];
      continue;
    }
    sentences.push(part);
  }
  const out = [];
  for (const sent of sentences) {
    if (sent.length <= maxChars) { out.push(sent); continue; }
    let cur = "";
    for (const piece of sent.split(/(?<=[,;:،؛])\s+/)) {
      if (!piece) continue;
      if (cur && cur.length + 1 + piece.length > maxChars) {
        out.push(cur.trim());
        cur = piece;
      } else {
        cur = (cur ? cur + " " : "") + piece;
      }
      while (cur.length > maxChars) {
        let cut = cur.lastIndexOf(" ", maxChars);
        if (cut <= 0) cut = maxChars;
        out.push(cur.slice(0, cut).trim());
        cur = cur.slice(cut).trim();
      }
    }
    if (cur.trim()) out.push(cur.trim());
  }
  return out.filter(Boolean);
}

function _browserMoodFactors() {
  const label = S.mood?.label;
  const table = {
    calm: [0.96, -0.03], happy: [1.03, 0.03], excited: [1.05, 0.05],
    playful: [1.03, 0.04], sad: [0.93, -0.04], tired: [0.92, -0.04],
    stressed: [0.95, -0.03], anxious: [0.95, -0.03], angry: [0.97, -0.02],
    curious: [1.02, 0.03], urgent: [1.06, 0.0],
  };
  return table[label] || [1.0, 0.0];
}

function _browserSpeakOne(clean, profile, token = S.ttsToken) {
  return new Promise((resolve) => {
    if (!window.speechSynthesis) { resolve(false); return; }
    if (token !== S.ttsToken) { resolve(false); return; }
    const u = new SpeechSynthesisUtterance(normalizeSpeechText(clean));
    u.lang = LANG_LOCALE[uiLang()] || "en-US";
    const match = pickBrowserVoice(profile);
    if (match) u.voice = match;
    const [moodRate, moodPitch] = _browserMoodFactors();
    let rate = (profile.rate ?? profile.browser_rate ?? 1.0) * moodRate;
    let pitch = (profile.pitch ?? profile.browser_pitch ?? 1.0) + moodPitch;
    if (profile.kind === "browser" || profile.kind === "sapi") {
      rate = 1.0 * moodRate;
      pitch = (profile.browser_pitch ?? 1.0) + moodPitch;
    }
    u.rate = Math.max(0.7, Math.min(1.3, rate));
    u.pitch = Math.max(0.55, Math.min(1.8, pitch));
    u.volume = profile.volume ?? 1.0;
    let done = false;
    let started = false;
    const finish = () => {
      if (done) return;
      done = true;
      if (_speechFinish === finish) _speechFinish = null;
      setSpeaking(false);
      resolve(started);
    };
    _speechFinish = finish;
    u.onstart = () => { started = true; setSpeaking(true); };
    u.onend = finish;
    u.onerror = finish;
    setSpeaking(true);
    try { window.speechSynthesis.speak(u); } catch { finish(); }
  });
}

async function browserSpeak(clean, profile, token = S.ttsToken) {
  const chunks = splitSpeechChunks(normalizeSpeechText(clean), 180);
  let any = false;
  for (const chunk of chunks) {
    if (token !== S.ttsToken) break;
    if (!chunk) continue;
    const ok = await _browserSpeakOne(chunk, profile, token);
    if (token !== S.ttsToken) break;
    if (ok) any = true;
  }
  return any;
}

function prefetchTts(text, personaOverride = null) {
  if (!S.tts || !S.neuralTts) return;
  const clean = normalizeSpeechText(cleanSpeechMarkdown(text)).slice(0, 900).trim();
  if (!clean) return;
  const persona = personaOverride || (S.personas || []).find(x => x.id === S.personaId) || S.personas[0] || { voice_id: "pixi" };
  const profile = voiceProfileFor(persona);
  if (profile.kind === "browser") return;
  fetch("/api/tts", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      text: clean, voice_id: profile.id, persona_id: persona?.id || undefined,
      lang: uiLang(), mood: S.mood?.label || undefined,
      tone: profile.voice_tone || undefined,
      pitch: profile.voice_pitch != null ? `${profile.voice_pitch}Hz` : undefined,
    }),
  }).catch(() => {});
}

function _b64ToBlob(b64, mime) {
  const bin = atob(String(b64 || ""));
  const len = bin.length;
  const bytes = new Uint8Array(len);
  for (let i = 0; i < len; i++) bytes[i] = bin.charCodeAt(i);
  return new Blob([bytes], { type: mime || "audio/mpeg" });
}

function _playAudioUrl(url, token) {
  return new Promise((resolve) => {
    if (token !== S.ttsToken) {
      try { URL.revokeObjectURL(url); } catch { /* noop */ }
      resolve(false);
      return;
    }
    const audio = new Audio(url);
    audio.dataset.url = url;
    S.ttsAudio = audio;
    let done = false;
    let played = false;
    const finish = () => {
      if (done) return;
      done = true;
      if (_speechFinish === finish) _speechFinish = null;
      try { URL.revokeObjectURL(url); } catch { /* noop */ }
      if (S.ttsAudio === audio) S.ttsAudio = null;
      setSpeaking(false);
      resolve(played);
    };
    _speechFinish = finish;
    audio.onended = finish;
    audio.onerror = finish;
    audio.onpause = () => { if (token !== S.ttsToken) finish(); };
    setSpeaking(true);
    audio.play().then(() => { played = true; }).catch(() => { finish(); });
  });
}

async function _playSpeechStream(item) {
  const { token, rawText, persona, profile } = item;
  if (token !== S.ttsToken) return false;
  const ctrl = new AbortController();
  S._ttsFetchCtrl = ctrl;
  const queue = [];
  let waiter = null;
  let producerDone = false;
  let cancelled = false;
  let audioStarted = false;
  let watchdog = null;
  const wake = () => { if (waiter) { const w = waiter; waiter = null; w(); } };
  const cleanup = () => {
    cancelled = true;
    while (queue.length) {
      const c = queue.shift();
      try { URL.revokeObjectURL(c.url); } catch { /* noop */ }
    }
    wake();
  };
  _speechCleanup = cleanup;
  const armWatchdog = () => {
    if (watchdog) clearTimeout(watchdog);
    watchdog = setTimeout(() => { try { ctrl.abort(); } catch { /* noop */ } }, 60000);
  };
  armWatchdog();
  const producer = (async () => {
    try {
      const res = await fetch("/api/speech/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text: rawText,
          voice_id: profile.id,
          persona_id: persona?.id || S.personaId || undefined,
          lang: uiLang(),
          mood: S.mood?.label || undefined,
          tone: profile.voice_tone || undefined,
          pitch: profile.voice_pitch != null ? `${profile.voice_pitch}Hz` : undefined,
        }),
        signal: ctrl.signal,
      });
      if (!res.ok) throw new Error(`speech ${res.status}`);
      if (!res.body) throw new Error("streaming unsupported");
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      while (true) {
        const part = await reader.read();
        if (part.done) break;
        if (token !== S.ttsToken || cancelled) {
          try { await reader.cancel(); } catch { /* noop */ }
          break;
        }
        armWatchdog();
        buf += decoder.decode(part.value, { stream: true });
        let nl;
        while ((nl = buf.indexOf("\n")) >= 0) {
          const line = buf.slice(0, nl).trim();
          buf = buf.slice(nl + 1);
          if (!line) continue;
          let msg;
          try { msg = JSON.parse(line); } catch { continue; }
          if (msg.type === "chunk" && msg.audio) {
            try {
              const url = URL.createObjectURL(_b64ToBlob(msg.audio, msg.mime));
              if (cancelled || token !== S.ttsToken) {
                try { URL.revokeObjectURL(url); } catch { /* noop */ }
              } else {
                queue.push({ url, index: msg.index });
                wake();
              }
            } catch { /* skip one malformed chunk */ }
          }
        }
      }
    } catch { /* aborted or offline: caller falls back to browser voice */ }
    finally {
      producerDone = true;
      wake();
      if (S._ttsFetchCtrl === ctrl) S._ttsFetchCtrl = null;
    }
  })();
  try {
    while (token === S.ttsToken && !cancelled) {
      if (!queue.length) {
        if (producerDone) break;
        await new Promise(res => { waiter = res; });
        continue;
      }
      const next = queue.shift();
      const ok = await _playAudioUrl(next.url, token);
      if (ok) audioStarted = true;
      if (token !== S.ttsToken || cancelled) break;
      if (!ok && !audioStarted) {
        // Browser refused or failed playback: stop generating and fall back.
        while (queue.length) {
          const c = queue.shift();
          try { URL.revokeObjectURL(c.url); } catch { /* noop */ }
        }
        try { ctrl.abort(); } catch { /* noop */ }
        break;
      }
    }
  } finally {
    if (watchdog) clearTimeout(watchdog);
    if (_speechCleanup === cleanup) _speechCleanup = null;
    cleanup();
    try { await producer; } catch { /* noop */ }
  }
  if (token !== S.ttsToken) return audioStarted;
  if (!audioStarted) {
    setSpeaking(false);
    return await browserSpeak(item.spoken, profile, token);
  }
  return true;
}

async function _playSpeechItem(item) {
  const { token, spoken, profile } = item;
  if (token !== S.ttsToken) return;
  if (S.neuralTts && profile.kind !== "browser") {
    await _playSpeechStream(item);
    return;
  }
  await browserSpeak(spoken, profile, token);
}

async function _drainSpeechQueue() {
  if (S.speechBusy) return;
  S.speechBusy = true;
  try {
    while (S.speechQueue.length) {
      const item = S.speechQueue.shift();
      if (item.token !== S.ttsToken) continue;
      try { await _playSpeechItem(item); } catch { /* ignore one utterance failure */ }
    }
  } finally {
    S.speechBusy = false;
    if (S.speechQueue.length) _drainSpeechQueue();
    else setSpeaking(false);
  }
}

function speak(text, personaOverride = null, opts = {}) {
  if (!S.tts && !opts.force) return;
  const raw = String(text ?? "").trim();
  if (!raw) return;
  const cleaned = normalizeSpeechText(cleanSpeechMarkdown(raw)).slice(0, 4000);
  if (!cleaned.trim()) return;
  const rawText = raw.slice(0, 4000);
  const persona = personaOverride || (S.personas || []).find(x => x.id === S.personaId) || S.personas[0] || { voice_id: "pixi" };
  const profile = voiceProfileFor(persona);
  // A new response normally replaces any in-flight speech unless opts.queue is true
  // (used for sequential multi-character team rounds where each character speaks in turn).
  if (!opts.queue) stopSpeech();
  const token = S.ttsToken;
  S.speechQueue.push({ token, rawText, spoken: cleaned, persona, profile });
  _drainSpeechQueue();
}

function speakSequence(turns, opts = {}) {
  if (!Array.isArray(turns) || !turns.length) return;
  if (!S.tts && !opts.force) return;
  stopSpeech();
  for (const t of turns) {
    const line = String((t && t.reply) || "").trim();
    if (!line) continue;
    const p = (t.persona_id && (S.personas || []).find(x => x.id === t.persona_id)) || t.persona || null;
    speak(line, p, { ...opts, queue: true });
  }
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
  // Show all available unlock methods as equal alternatives.
  const hasFace = !!S.faceEnrolled;
  const hasPin = !!S.hasPin;

  $("#unlock-method-face").style.display = hasFace ? "flex" : "none";
  $("#unlock-method-pin").style.display = hasPin ? "flex" : "none";
  const div = $("#unlock-divider");
  if (div) div.style.display = (hasFace || hasPin) ? "flex" : "none";
  // Voice mic is always shown (voice packages can be scanned/imported).
  $("#unlock-mic").style.display = "grid";

  $("#unlock-status").textContent = "";
  $("#unlock-status").className = "status";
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
    S.token = res.token;
    sessionStorage.setItem("pixi_token", S.token);
    S.partial = "";
    await enterApp("", { greetName: res.speaker || "" });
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
      await enterApp("");
    } else {
      $("#unlock-status").textContent = res.message || "Wrong PIN.";
      $("#unlock-status").className = "status bad";
    }
  } catch (err) { toast(err.message, "bad"); }
}

/* ------------------------------------------------------------------ */
/* camera / face */
/* ------------------------------------------------------------------ */
const CAMERA_PREF_KEY = "pixi_camera_id";
let cameraDevices = [];
let camera = { stream: null, mode: null, shots: [], need: 1, name: "", activeId: "" };
const obCam = { stream: null, urls: [], activeId: "" };

function preferredCameraId() {
  try { return localStorage.getItem(CAMERA_PREF_KEY) || ""; } catch { return ""; }
}

function savePreferredCameraId(id) {
  try {
    if (id) localStorage.setItem(CAMERA_PREF_KEY, id);
    else localStorage.removeItem(CAMERA_PREF_KEY);
  } catch { /* storage unavailable */ }
}

// No facingMode and no deviceId when id is empty: Chromium picks the Windows
// default camera.  A saved deviceId is used only when the user picked one.
function cameraConstraints(deviceId, hd = false) {
  const video = hd
    ? { width: { ideal: 1920 }, height: { ideal: 1080 } }
    : { width: { ideal: 640 }, height: { ideal: 480 } };
  if (deviceId) video.deviceId = { exact: deviceId };
  return video;
}

async function acquireCameraStream(deviceId, opts = {}) {
  if (!navigator.mediaDevices?.getUserMedia) throw new Error("Camera not available.");
  return navigator.mediaDevices.getUserMedia({ video: cameraConstraints(deviceId, !!opts.hd), audio: false });
}

async function openPreferredCameraStream(opts = {}) {
  const wanted = preferredCameraId();
  if (!wanted) return acquireCameraStream("", opts);
  try {
    return await acquireCameraStream(wanted, opts);
  } catch {
    savePreferredCameraId("");
    return acquireCameraStream("", opts);
  }
}

async function listCameras() {
  try {
    const devices = await navigator.mediaDevices.enumerateDevices();
    const seen = new Set();
    cameraDevices = [];
    devices.forEach((d) => {
      if (d.kind !== "videoinput" || !d.deviceId || seen.has(d.deviceId)) return;
      seen.add(d.deviceId);
      cameraDevices.push({
        deviceId: d.deviceId,
        label: (d.label || "").trim() || `Camera ${cameraDevices.length + 1}`,
      });
    });
  } catch {
    cameraDevices = [];
  }
  return cameraDevices;
}

function fillCameraSelect(sel, activeId) {
  if (!sel) return;
  const ids = new Set(cameraDevices.map((d) => d.deviceId));
  const selected = activeId && ids.has(activeId) ? activeId : "";
  const opts = ['<option value="">Default camera</option>'];
  cameraDevices.forEach((d, i) => {
    const label = d.label || `Camera ${i + 1}`;
    opts.push(`<option value="${escapeHtml(d.deviceId)}">${escapeHtml(label)}</option>`);
  });
  sel.innerHTML = opts.join("");
  sel.value = selected;
}

async function refreshCameraOptions(activeId) {
  await listCameras();
  fillCameraSelect($("#camera-select"), activeId);
  fillCameraSelect($("#ob-camera-select"), activeId);
  fillCameraSelect($("#face-camera-select"), activeId || preferredCameraId());
  fillCameraSelect($("#teach-camera-select"), activeId || preferredCameraId());
}

// Swap the live stream in place.  The previous stream is stopped only after
// the new camera actually opens, so a failed switch never leaves a black view.
async function applyCameraSelection(dev, videoEl, select, wanted, opts = {}) {
  if (!dev || !videoEl) return false;
  if (select) select.disabled = true;
  const previous = dev.stream;
  try {
    let stream;
    let chosen = wanted || "";
    try {
      stream = await acquireCameraStream(chosen, opts);
    } catch (err) {
      if (!chosen) throw err;
      stream = await acquireCameraStream("", opts);
      chosen = "";
      toast("Couldn't open that camera — switched to the default camera.", "bad");
    }
    dev.stream = stream;
    dev.activeId = chosen;
    savePreferredCameraId(chosen);
    videoEl.srcObject = stream;
    try { await videoEl.play(); } catch { /* autoplay attr handles it */ }
    if (previous && previous !== stream) previous.getTracks().forEach((t) => t.stop());
    await refreshCameraOptions(chosen);
    return true;
  } catch (err) {
    if (!opts.quiet) toast("Camera unavailable: " + err.message, "bad");
    if (select) select.value = dev.activeId || "";
    return false;
  } finally {
    if (select) select.disabled = false;
  }
}

async function switchCameraDevice(kind, select) {
  const wanted = select?.value || "";
  if (kind === "ob") {
    await applyCameraSelection(obCam, $("#ob-camera"), select, wanted, { quiet: true });
  } else {
    await applyCameraSelection(camera, $("#camera"), select, wanted);
  }
}

async function openCamera(mode, name = "", profileId = "") {
  camera.mode = mode;
  camera.shots = [];
  camera.name = name;
  camera.profileId = profileId || "";
  camera.need = mode === "enroll" ? 3 : 1;
  $("#camera-title").textContent = mode === "enroll" ? "Enroll your face" : "Face scan";
  const sub = $("#camera-sub");
  if (sub) sub.textContent = mode === "enroll" ? "Take three angles for your face profile" : "Face unlock";
  $("#camera-hint").textContent = mode === "enroll"
    ? "Capture three angles: straight, slightly left, slightly right."
    : "Look straight at the camera in good light.";
  $("#camera-count").textContent = "";
  const st = $("#camera-status");
  if (st) { st.textContent = ""; st.className = "face-status"; }
  const shoot = $("#camera-shoot");
  if (shoot) shoot.disabled = false;
  $("#camera-modal").classList.remove("hidden");
  const opened = await applyCameraSelection(
    camera, $("#camera"), $("#camera-select"), preferredCameraId(),
  );
  if (!opened) closeCamera();
}

function closeCamera() {
  if (camera.stream) camera.stream.getTracks().forEach(t => t.stop());
  camera.stream = null;
  camera.activeId = "";
  const v = $("#camera");
  if (v) v.srcObject = null;
  $("#camera-modal").classList.add("hidden");
}

async function captureShot() {
  const v = $("#camera");
  const btn = $("#camera-shoot");
  const status = $("#camera-status");
  const setStatus = (msg, kind = "") => {
    if (!status) return;
    status.textContent = msg;
    status.className = "face-status" + (kind ? " " + kind : "");
  };
  if (!camera.stream || !v || !v.videoWidth) {
    setStatus("Camera is still warming up — wait a moment and try again.", "bad");
    return;
  }
  if (btn) btn.disabled = true;
  setStatus("Capturing…");
  try {
    const c = document.createElement("canvas");
    c.width = v.videoWidth || 640;
    c.height = v.videoHeight || 480;
    c.getContext("2d").drawImage(v, 0, 0, c.width, c.height);
    const blob = await new Promise(r => c.toBlob(r, "image/jpeg", 0.92));
    camera.shots.push(blob);
    $("#camera-count").textContent = `${camera.shots.length}/${camera.need} captured`;
    if (camera.shots.length < camera.need) {
      setStatus(`Angle captured — now take angle ${camera.shots.length + 1} of ${camera.need}.`);
      return;
    }

    if (camera.mode === "enroll") {
      setStatus("Enrolling your face…");
      const form = new FormData();
      form.append("name", camera.name || "owner");
      if (camera.profileId) form.append("profile_id", camera.profileId);
      camera.shots.forEach((b, i) => form.append("files", b, `face-${i}.jpg`));
      const res = await apiForm("/api/face/enroll", form);
      closeCamera();
      if (res.ok) {
        const added = camera.profileId ? "Face samples added." : "Face enrolled.";
        toast(added, "ok");
        S.faceEnrolled = true;
        await loadState().catch(() => {});
        if (!$("#settings-modal").classList.contains("hidden")) await openSettings();
      } else {
        toast(res.error || res.detail || "Face enrollment failed", "bad");
      }
      return;
    }

    setStatus("Checking your face…");
    const form = new FormData();
    form.append("image", camera.shots[0], "face.jpg");
    const headers = {};
    if (S.partial) headers["X-Pixi-Token"] = S.partial;
    const raw = await fetch("/api/face/verify", { method: "POST", headers, body: form });
    const res = await raw.json().catch(() => ({}));
    if (res.ok) {
      setStatus("Face recognised — unlocking…", "ok");
      closeCamera();
      S.token = res.token;
      sessionStorage.setItem("pixi_token", S.token);
      S.partial = "";
      await enterApp("", { greetName: res.name || "" });
      return;
    }
    camera.shots = [];
    $("#camera-count").textContent = "";
    if (res.reason === "not_enrolled") {
      setStatus("No face is enrolled yet. Enroll one in Settings → Face identity.", "bad");
    } else if (raw.status && raw.status >= 400 && res.detail) {
      setStatus(String(res.detail), "bad");
    } else if (res.message) {
      setStatus(res.message, "bad");
    } else {
      setStatus("Face didn't match. Try again with better light, or use voice / PIN.", "bad");
    }
  } catch (err) {
    camera.shots = [];
    setStatus("Face check failed: " + (err.message || "unknown error"), "bad");
  } finally {
    if (btn) btn.disabled = false;
  }
}

/* ------------------------------------------------------------------ */
/* state + personas */
/* ------------------------------------------------------------------ */
async function loadState() {
  const st = await api("/api/state");
  await loadAvatars();
  S.personas = st.personas || [];
  S.managerId = st.manager_persona_id || (S.personas.find(p => p.is_manager)?.id) || "pixi";
  if (Array.isArray(st.tasks)) S.tasks = st.tasks;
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

  const ep = $("#engine-pill"); if (ep) { ep.textContent = "opencode"; ep.classList.toggle("live", true); ep.classList.toggle("off", false); }
  const vp = $("#voice-pill"); if (vp) { vp.textContent = st.voices?.length ? `${st.voices.length} voice filter${st.voices.length > 1 ? "s" : ""}` : "voice filter off"; }
  $("#unlock-voices").textContent = st.voices?.length
    ? "Enrolled: " + st.voices.map(v => v.name).join(", ")
    : "No voice packages found yet.";
  $("#node-memory-count").textContent = st.stats?.memories ?? 0;

  renderPersonas();
  renderTaskPanel();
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
  const active = activeTaskFor(p.id);
  if (active) {
    const lead = active.status === "queued" ? "Queued" : "Working";
    const line = `${lead}: ${String(active.task || "").slice(0, 90)} - ${active.message || ""}`;
    setCharacterPose("idle", line);
    return line;
  }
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
  const brandAvatar = $("#brand-avatar");
  if (brandAvatar) {
    setAvatarSlot(brandAvatar, p);
    brandAvatar.title = p.name || "PIXI";
    brandAvatar.setAttribute("aria-label", p.name || "PIXI");
  } else setAvatarSlot($("#brand"), p);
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
  setTimeout(async () => {
    const line = await loadCharacterGreeting(!!opts.speak);
    if (opts.chatIntro && line) {
      addMessage("assistant", line, `Switched to ${p.name || "character"}`, p, "task-notify");
    }
  }, 800);
}

function activeTasksFor(pid) {
  return (S.tasks || []).filter(t => t.target_id === pid && (t.status === "queued" || t.status === "running"));
}

function activeTaskFor(pid) {
  const list = activeTasksFor(pid);
  if (!list.length) return null;
  return list.find(t => t.status === "running") || list[0];
}

function taskElapsedText(task) {
  const started = Number(task.started_at || task.created_at || 0);
  if (!started) return "";
  const end = task.finished_at ? Number(task.finished_at) : (Date.now() / 1000);
  const secs = Math.max(0, Math.round(end - started));
  return secs >= 60 ? `${Math.floor(secs / 60)}m ${secs % 60}s` : `${secs}s`;
}

function renderTaskPanel() {
  const panel = $("#task-panel");
  if (!panel) return;
  // Show ALL active (queued/running) tasks across every persona — not just the
  // currently selected one — so the manager's work is visible no matter who is active.
  const all = (S.tasks || [])
    .filter(t => t.status === "queued" || t.status === "running")
    .sort((a, b) => (a.created_at || 0) - (b.created_at || 0));
  if (!all.length) {
    panel.classList.add("hidden");
    panel.innerHTML = "";
    return;
  }
  panel.classList.remove("hidden");
  panel.innerHTML = all.map(t => {
    const p = (S.personas || []).find(x => x.id === t.target_id) || {};
    const queued = t.status === "queued";
    const steps = (t.steps || []).slice(-3).map(s => `<li>${escapeHtml(s.text || "")}</li>`).join("");
    const avatarUrl = p.avatar_img ? avatarFace(p.avatar_img) : "";
    return `<div class="task-card ${queued ? "queued" : "running"}" data-task="${escapeHtml(t.id || "")}">
      <div class="task-card-top">
        <span class="task-pulse"></span>
        <span class="task-avatar">${avatarUrl ? `<img src="${escapeHtml(avatarUrl)}" alt="" />` : escapeHtml((p.avatar || (p.name || "?")[0]) || "")}</span>
        <div class="task-meta">
          <b>${escapeHtml(p.name || t.target_name || "Character")}</b>
          <span class="task-role">${queued ? "Queued" : "Working"}</span>
          <span class="task-elapsed" data-task-elapsed="${escapeHtml(t.id || "")}">${escapeHtml(taskElapsedText(t))}</span>
        </div>
      </div>
      <div class="task-desc">${escapeHtml(t.task || "")}</div>
      <div class="task-msg">${escapeHtml(t.message || "")}</div>
      ${steps ? `<ul class="task-steps">${steps}</ul>` : ""}
      <div class="task-origin">assigned by ${escapeHtml(t.origin_name || "manager")}${t.model ? ` / ${escapeHtml(t.model)}` : ""}</div>
    </div>`;
  }).join("");
}


/* ------------------------------------------------------------------ */
/* Character Workspace (classic view office scene)                     */
/* ------------------------------------------------------------------ */
const WS_WALK_FRAMES = ["walk1", "walk2", "walk3", "walk4"];
const WS_IDLE_BEHAVIORS = ["idle", "happy", "sleep", "surprised", "side"];
const WS_SOCIAL_LINES = ["...", "☕?", "ok!", "🙂", "brb", "hmm"];
const WS_CFG = {
  tickMs: 120,
  ambientMin: 4500,
  ambientMax: 11000,
  breakMin: 9000,
  breakMax: 18000,
  socialMin: 5000,
  socialMax: 9000,
  callGap: 550,
  noticeMs: 900,
  ackMs: 1200,
  doneMs: 1800,
  reportMs: 1600,
  walkSpeed: 0.18, // percent per tick
};

function wsNow() { return Date.now(); }
function wsRand(min, max) { return min + Math.random() * (max - min); }
function wsPick(arr) { return arr[Math.floor(Math.random() * arr.length)]; }
function wsHash(pid) {
  let h = 0;
  for (const c of String(pid || "")) h = (h * 31 + c.charCodeAt(0)) >>> 0;
  return h;
}
function wsColor(p) {
  const c = String(p?.color || "").trim();
  return /^#[0-9a-f]{3,8}$/i.test(c) ? c : "#7dd3fc";
}
function wsPoseUrl(pid, pose) {
  return `/api/characters/${encodeURIComponent(pid)}/poses/${encodeURIComponent(pose)}.webp`;
}
function wsTruncate(text, n) {
  const s = String(text || "").replace(/\s+/g, " ").trim();
  return s.length > n ? s.slice(0, Math.max(1, n - 1)).trimEnd() + "…" : s;
}
function wsManager() {
  const people = S.personas || [];
  const mid = S.managerId || people.find(p => p.is_manager)?.id || people[0]?.id || "";
  return people.find(p => p.id === mid) || people[0] || null;
}
function wsIsManager(pid) { const m = wsManager(); return !!(m && m.id === pid); }
function wsInit() {
  S.ws = S.ws || {};
  S.ws.agents = S.ws.agents || {};
  S.ws.delegationQ = S.ws.delegationQ || [];
  S.ws.delegationBusy = !!S.ws.delegationBusy;
  S.ws.lastTick = S.ws.lastTick || 0;
  S.ws.raf = S.ws.raf || 0;
  S.ws.builtFor = S.ws.builtFor || "";
  S.ws.callFx = S.ws.callFx || null;
  return S.ws;
}

const WS_POINTS = {
  managerDesk: { x: 79, y: 38, room: "manager" },
  door:        { x: 63, y: 58, room: "hall" },
  hallMid:     { x: 40, y: 72, room: "hall" },
  hallLeft:    { x: 18, y: 72, room: "hall" },
  lounge:      { x: 79, y: 82, room: "lounge" },
  coffee:      { x: 72, y: 82, room: "lounge" },
  cooler:      { x: 86, y: 82, room: "lounge" },
};
function wsOpenSlotsPerRoom() { return 4; }
function wsRoomCount() {
  const workers = (S.personas || []).filter(p => !wsIsManager(p.id));
  return Math.max(1, Math.ceil(workers.length / wsOpenSlotsPerRoom()));
}
function wsRoomPage() {
  const ws = wsInit();
  const max = wsRoomCount() - 1;
  ws.roomPage = Math.min(Math.max(0, Number(ws.roomPage || 0)), max);
  return ws.roomPage;
}
function wsDeskPoint(pid) {
  // deterministic desk slot in open workspace (kept inside open room area)
  const ids = (S.personas || []).filter(p => !wsIsManager(p.id)).map(p => p.id);
  const idx = Math.max(0, ids.indexOf(pid));
  const slot = idx % wsOpenSlotsPerRoom();
  const col = slot % 2;
  const row = Math.floor(slot / 2);
  // Open room is the left grid column (~0-60% of full floor). Keep desks inside it.
  const xs = [28, 62];
  const ys = [42, 68];
  return { x: xs[col] ?? 28, y: ys[row] ?? 68, room: "open", idx, slot, roomIndex: Math.floor(idx / wsOpenSlotsPerRoom()) };
}
function wsPoint(name, pid) {
  if (name === "desk") return pid && wsIsManager(pid) ? WS_POINTS.managerDesk : wsDeskPoint(pid);
  if (name === "lounge") return WS_POINTS.lounge;
  if (name === "coffee") return WS_POINTS.coffee;
  if (name === "hall") return WS_POINTS.hallMid;
  if (name === "door") return WS_POINTS.door;
  return WS_POINTS[name] || WS_POINTS.hallMid;
}
function wsCanEnterManagerRoom(pid, reason) {
  if (wsIsManager(pid)) return true;
  const r = String(reason || "").toLowerCase();
  return r === "critical" || r === "critical_report" || r === "failure" || r === "report_critical";
}
function wsPath(from, toName, pid, opts = {}) {
  // simple waypoint routing that avoids walking through desks/walls.
  let destName2 = toName;
  const atManager = wsIsManager(pid);
  // Non-managers may not enter manager room unless it's a critical report.
  if (destName2 === "managerDesk" && !wsCanEnterManagerRoom(pid, opts.reason)) {
    destName2 = "door"; // wait outside
  }
  const to = wsPoint(destName2, pid);
  const startRoom = from?.room || (atManager ? "manager" : "open");
  const destRoom = to.room;
  const pts = [];
  const push = (p) => { if (!p) return; const last = pts[pts.length - 1]; if (!last || Math.abs(last.x-p.x) > 0.5 || Math.abs(last.y-p.y) > 0.5) pts.push({x:p.x,y:p.y,room:p.room||destRoom}); };
  // leave source area to hallway
  if (startRoom === "manager" && destRoom !== "manager") { push(WS_POINTS.managerDesk); push(WS_POINTS.door); push(WS_POINTS.hallMid); }
  else if (startRoom === "lounge" && destRoom !== "lounge") { push(from); push(WS_POINTS.hallMid); }
  else if (startRoom === "open" && destRoom !== "open") { push(from); push(WS_POINTS.hallMid); }
  else { push(from); }
  // enter destination
  if (destRoom === "manager") {
    if (wsCanEnterManagerRoom(pid, opts.reason)) { push(WS_POINTS.hallMid); push(WS_POINTS.door); push(WS_POINTS.managerDesk); }
    else { push(WS_POINTS.hallMid); push(WS_POINTS.door); }
  } else if (destRoom === "lounge") { push(WS_POINTS.hallMid); push(destName2 === "coffee" ? WS_POINTS.coffee : WS_POINTS.lounge); }
  else if (destRoom === "open") { push(WS_POINTS.hallMid); push(to); }
  else { push(to); }
  // ensure final
  push(to);
  return pts.length ? pts : [from || to, to];
}

function wsEnsureAgent(pid) {
  const ws = wsInit();
  if (ws.agents[pid]) return ws.agents[pid];
  const h = wsHash(pid);
  const desk = wsPoint("desk", pid);
  const a = {
    id: pid,
    state: "IDLE_DESK",        // WORKING | IDLE_DESK | WALKING | BREAK | SOCIAL
    pose: "idle",
    x: desk.x, y: desk.y, dir: 1,
    room: desk.room,
    target: null, path: [], walkFrame: 0,
    nextAmbient: wsNow() + wsRand(800, 4500) + (h % 2000),
    nextBlink: wsNow() + wsRand(1200, 3500),
    blinkUntil: 0,
    bubble: "", bubbleUntil: 0,
    taskTitle: "",
    phase: "", phaseUntil: 0, phaseTaskId: "",
    seatAction: "monitor", seatUntil: 0,
    socialWith: "",
    bob: 0,
  };
  ws.agents[pid] = a;
  return a;
}

function wsSetBubble(a, text, ms) {
  a.bubble = text || "";
  a.bubbleUntil = text ? (wsNow() + (ms || 1800)) : 0;
}
function wsCurrentTask(pid) { return activeTaskFor(pid); }
function wsHasWork(pid) { return activeTasksFor(pid).length > 0; }

function wsDesiredBaseState(a) {
  if (wsHasWork(a.id)) return "WORKING";
  if (a.state === "BREAK" && wsNow() < a.breakUntil) return "BREAK";
  if (a.state === "SOCIAL" && wsNow() < a.socialUntil) return "SOCIAL";
  if (a.state === "WALKING") return "WALKING";
  return "IDLE_DESK";
}

function wsGoTo(a, destName, reason) {
  let dest = destName;
  const reasonStr = String(reason || "");
  // Only manager may enter manager room; others only for critical report.
  if (dest === "managerDesk" && !wsCanEnterManagerRoom(a.id, reasonStr)) {
    dest = "door"; // report from doorway
  }
  const from = { x: a.x, y: a.y, room: a.room };
  const path = wsPath(from, dest, a.id, { reason: reasonStr });
  a.path = path.slice(1); // first is current
  a.target = dest;
  a.state = "WALKING";
  a.walkReason = reasonStr || dest;
  a.walkFrame = 0;
}
function wsAtPoint(a, p, eps=1.8) { return Math.abs(a.x - p.x) < eps && Math.abs(a.y - p.y) < eps; }
function wsArrive(a) {
  const dest = a.target;
  a.path = []; a.target = null;
  if (dest === "desk") {
    a.state = wsHasWork(a.id) ? "WORKING" : "IDLE_DESK";
    a.pose = wsHasWork(a.id) ? "side" : "idle";
    a.nextAmbient = wsNow() + wsRand(WS_CFG.ambientMin, WS_CFG.ambientMax);
    if (a._afterArrive) { const fn = a._afterArrive; a._afterArrive = null; try { fn(); } catch(e){} }
  } else if (dest === "lounge" || dest === "coffee" || dest === "cooler") {
    a.state = "BREAK";
    a.breakUntil = wsNow() + wsRand(WS_CFG.breakMin, WS_CFG.breakMax);
    a.pose = wsPick(["happy", "idle", "side"]);
    if (a._afterArrive) {
      const fn = a._afterArrive;
      a._afterArrive = null;
      try { fn(); } catch (e) {}
    }
    a.nextAmbient = wsNow() + wsRand(WS_CFG.ambientMin, WS_CFG.ambientMax);
  } else {
    a.state = "IDLE_DESK";
    if (a._afterArrive) {
      const fn = a._afterArrive;
      a._afterArrive = null;
      try { fn(); } catch (e) {}
    }
  }
}

const WS_LIFE = { timer: null, inFlight: false, recent: [] };

async function wsTriggerAutonomousLife() {
  if (WS_LIFE.inFlight) return;
  if (!document.body.classList.contains("classic")) return;
  if (document.hidden) return;
  const ws = wsInit();
  const idle = (S.personas || []).filter((p) => {
    const a = ws.agents[p.id];
    if (!a || wsHasWork(p.id)) return false;
    if (a.state === "WALKING" || a.state === "SOCIAL") return false;
    if (a.bubble && wsNow() < a.bubbleUntil) return false;
    return true;
  });
  if (!idle.length) return;
  WS_LIFE.inFlight = true;
  try {
    const res = await api("/api/workspace/life", {
      method: "POST",
      body: JSON.stringify({
        idle_ids: idle.map((p) => p.id),
        recent: WS_LIFE.recent.slice(-6),
      }),
    });
    if (!res || !res.ok || !res.line_a) return;
    const a = ws.agents[res.actor_a];
    if (!a || wsHasWork(a.id)) return;
    WS_LIFE.recent.push(res.line_a);
    if (res.line_b) WS_LIFE.recent.push(res.line_b);
    if (WS_LIFE.recent.length > 10) WS_LIFE.recent = WS_LIFE.recent.slice(-10);

    const place = res.place || "lounge";
    if (res.kind === "banter" && res.actor_b && res.line_b) {
      const b = ws.agents[res.actor_b];
      if (b && !wsHasWork(b.id)) {
        const startBanter = () => {
          a.state = "SOCIAL";
          b.state = "SOCIAL";
          a.socialUntil = wsNow() + 9000;
          b.socialUntil = wsNow() + 9000;
          a.pose = res.pose_a || "happy";
          a.bubbleKind = "cloud";
          wsSetBubble(a, res.line_a, 4600);
          setTimeout(() => {
            if (!wsHasWork(b.id) && document.body.classList.contains("classic")) {
              b.pose = res.pose_b || "happy";
              b.bubbleKind = "cloud";
              wsSetBubble(b, res.line_b, 4800);
            }
          }, 2200);
        };
        if (place !== "desk") {
          a._afterArrive = startBanter;
          wsGoTo(a, place, "life");
          wsGoTo(b, place === "coffee" ? "lounge" : place, "life");
        } else {
          startBanter();
        }
        return;
      }
    }

    const doSolo = () => {
      a.pose = res.pose_a || "idle";
      a.bubbleKind = "cloud";
      wsSetBubble(a, res.line_a, 4800);
    };
    if (place !== "desk") {
      a._afterArrive = doSolo;
      wsGoTo(a, place, "life");
    } else {
      doSolo();
    }
  } catch { /* ignore transient offline/rate-limit */ }
  finally {
    WS_LIFE.inFlight = false;
  }
}

function wsStartAutonomousLifeLoop() {
  if (WS_LIFE.timer) return;
  const schedule = () => {
    const delay = 14000 + Math.floor(Math.random() * 9000);
    WS_LIFE.timer = setTimeout(async () => {
      WS_LIFE.timer = null;
      await wsTriggerAutonomousLife();
      schedule();
    }, delay);
  };
  schedule();
}

function wsStartWalkTick() {
  // rAF loop (replaces old interval timers). Only mutates DOM.
  const ws = wsInit();
  if (ws.raf) return;
  const loop = (ts) => {
    ws.raf = requestAnimationFrame(loop);
    if (!document.body.classList.contains("classic")) return;
    if (ts - (ws.lastTick || 0) < WS_CFG.tickMs) return;
    ws.lastTick = ts;
    wsTick(ts);
  };
  ws.raf = requestAnimationFrame(loop);
  wsStartAutonomousLifeLoop();
}
function wsWalkTick() { /* compat: rAF handles this now */ }
function wsRoamStep() { /* compat: rAF handles this now */ }


function wsTick(ts) {
  const ws = wsInit();
  const people = (S.personas || []);
  if (!people.length) return;
  const manager = wsManager();
  const now = wsNow();
  // ambient for each agent
  for (const p of people) {
    const a = wsEnsureAgent(p.id);
    // blink
    if (now >= a.nextBlink) { a.blinkUntil = now + 140; a.nextBlink = now + wsRand(1800, 4200); }
    // bubble expiry
    if (a.bubble && now > a.bubbleUntil) a.bubble = "";
    // hard failsafe: never stuck in transient phases
    if (a.phase && a.phaseUntil && now > a.phaseUntil + 8000) { a.phase = ""; a.phaseTaskId = ""; a._afterArrive = null; }
    // working truth from real tasks
    const hasWork = wsHasWork(p.id);
    if (hasWork) {
      a.taskTitle = String((wsCurrentTask(p.id) || {}).task || a.taskTitle || "Working...");
      const hasDelegation = !!((S.ws?.delegationQ || []).find(q => q.targetId === p.id)) || (a.phase && a.phase !== "DONE_CELEBRATE" && a.phase !== "REPORTING");
      const desk = wsPoint("desk", p.id);
      // While working: stay at designated desk until finished.
      if (a.phase !== "REPORTING") {
        const atDeskNow = (a.state === "WORKING" || a.state === "IDLE_DESK") || wsAtPoint(a, desk, 6);
        if (atDeskNow) {
          a.state = "WORKING"; a.room = desk.room; a.path = []; a.target = null;
          // logical coords synced to visual seat anchor during render; keep desk anchor as fallback
          if (!Number.isFinite(a.x) || !Number.isFinite(a.y)) { a.x = desk.x; a.y = desk.y; }
          a.pose = "side"; // stable seated working pose
        } else if (a.state !== "WALKING" && !hasDelegation) {
          // not at desk and not being handled by delegation sequence -> go back to desk
          wsGoTo(a, "desk", "work");
        }
      }
      if (a.state === "WORKING") a.pose = (a.seatAction === "sip" && now < a.seatUntil) ? "happy" : (a.seatAction === "think" && now < a.seatUntil) ? "surprised" : "side";
    } else {
      // no work: if was working, go idle (unless reporting/done anim)
      if (a.state === "WORKING" && !a.phase) { a.state = "IDLE_DESK"; a.pose = "idle"; a.taskTitle = ""; a.nextAmbient = now + wsRand(1500, 4000); }
    }
    // manager seated behavior (office mode: always pinned to manager desk seat)
    if (wsIsManager(p.id)) {
      if (a.phase) continue; // explicit action sequence controls manager
      if (a.state === "BREAK" || a.state === "SOCIAL") { wsGoTo(a, "desk", "return"); continue; }
      if (a.state !== "WALKING") {
        const desk = wsPoint("desk", p.id);
        a.x = desk.x; a.y = desk.y; a.room = desk.room; a.path = []; a.target = null;
        a.state = hasWork ? "WORKING" : "IDLE_DESK";
        a.seatAction = "seated";
        a.pose = "side"; // stable seated pose
      }
      continue;
    }
    // non-manager ambient
    if (a.phase) continue; // delegation sequence controls this agent (explicit movement allowed)
    if (hasWork) continue; // working stays put
    if (a.state === "WALKING") continue; // movement handled below (explicit)
    // Office mode: idle means sitting in designated chair. No random wandering/break/social drift.
    if (a.state === "BREAK" || a.state === "SOCIAL") { wsGoTo(a, "desk", "return"); continue; }
    if (a.state !== "IDLE_DESK") { a.state = "IDLE_DESK"; }
    {
      const desk = wsPoint("desk", p.id);
      a.x = desk.x; a.y = desk.y; a.room = desk.room; a.path = []; a.target = null;
      a.pose = "side"; // fixed seated pose (no standing idle animation)
      a.seatAction = "seated";
      a.seatUntil = 0;
    }
  }

  // safety: non-managers are not allowed inside manager room (except critical report)
  for (const p of people) {
    if (wsIsManager(p.id)) continue;
    const a = wsEnsureAgent(p.id);
    const inMgr = a.room === "manager" || (a.x > 66 && a.y < 60);
    const allowed = a.phase === "REPORTING" && (a._criticalReport || (ws._doneQueue||[]).some(d=>d.pid===p.id && d.critical));
    if (inMgr && !allowed) { const d = wsPoint("desk", p.id); a.x = d.x; a.y = d.y; a.room = d.room; a.state = wsHasWork(p.id) ? "WORKING" : "IDLE_DESK"; a.path=[]; a.target=null; }
  }

  // movement
  for (const p of people) {
    const a = wsEnsureAgent(p.id);
    if (a.state !== "WALKING" || !a.path.length) continue;
    const target = a.path[0];
    const dx = target.x - a.x, dy = target.y - a.y;
    const dist = Math.sqrt(dx*dx + dy*dy);
    const step = WS_CFG.walkSpeed * (ts - (a._lastMoveTs || ts) > 200 ? 1 : 1);
    if (dist <= step || dist < 0.4) {
      a.x = target.x; a.y = target.y; a.room = target.room || a.room;
      a.path.shift();
      if (!a.path.length) {
        // arrived
        const reason = a.walkReason;
        const dest = a.target;
        if (reason === "social" && dest === "hall") {
          // try to start social
          const other = people.map(x => wsEnsureAgent(x.id)).find(o => o.id !== a.id && !wsIsManager(o.id) && (o.state === "IDLE_DESK" || o.state === "SOCIAL") && !wsHasWork(o.id) && !o.phase);
          if (other && Math.random() < 0.55) {
            a.state = "SOCIAL"; a.socialUntil = now + wsRand(WS_CFG.socialMin, WS_CFG.socialMax); a.pose = "happy"; a.nextAmbient = now + 1000;
            wsSetBubble(a, wsPick(WS_SOCIAL_LINES), 1800);
            // bring other to hall if idle at desk
            if (other.state === "IDLE_DESK") { other.state = "SOCIAL"; other.socialUntil = a.socialUntil; other.pose = "happy"; wsSetBubble(other, wsPick(WS_SOCIAL_LINES), 1600); other.nextAmbient = now + 1400; other.socialWith = a.id; a.socialWith = other.id; wsGoTo(other, "hall", "meet"); /* will walk */ other.state = "WALKING"; }
          } else {
            a.state = "IDLE_DESK"; a.pose = "idle"; a.nextAmbient = now + wsRand(1200, 3000);
          }
          a.target = null; a.path = [];
        } else {
          wsArrive(a);
        }
      }
    } else {
      a.x += (dx / dist) * step;
      a.y += (dy / dist) * step;
      a.dir = dx < -0.1 ? -1 : (dx > 0.1 ? 1 : a.dir);
      a.walkFrame = (a.walkFrame + 1) % WS_WALK_FRAMES.length;
      a.pose = WS_WALK_FRAMES[a.walkFrame];
    }
    a._lastMoveTs = ts;
  }

  // delegation queue processing
  wsProcessDelegation(now);
  wsRenderDynamic();
}


function wsEnqueueDelegation(task) {
  const ws = wsInit();
  if (!task || !task.id) return;
  const target = String(task.target_id || "");
  if (!target) return;
  // don't duplicate for same task
  if (ws.delegationQ.find(x => x.taskId === task.id) || ws._delegationSeen?.has(task.id)) return;
  ws._delegationSeen = ws._delegationSeen || new Set();
  ws._delegationSeen.add(task.id);
  const mgr = wsManager();
  const item = {
    taskId: task.id,
    targetId: target,
    sourceId: String(task.source_id || mgr?.id || ""),
    title: String(task.task || "Task"),
    step: "CALL",
    stepUntil: wsNow() + 1400,
    started: wsNow(),
  };
  ws.delegationQ.push(item);
  // stagger: if busy, it will wait in queue
}
function wsOnTaskEvent(event, task) {
  if (!task) return;
  wsInit();
  if (event === "queued" || event === "started") {
    // Only animate delegation when this is an assignment to a worker (real event).
    // If source is missing, still show a light notice.
    wsEnqueueDelegation(task);
    // ensure agent reflects working soon
    const a = wsEnsureAgent(String(task.target_id || ""));
    a.taskTitle = String(task.task || a.taskTitle || "Working...");
  }
  if (event === "progress") {
    const a = wsEnsureAgent(String(task.target_id || ""));
    a.taskTitle = String(task.task || a.taskTitle || "Working...");
    if (task.message) a.lastProgress = String(task.message);
  }
}
function wsOnTaskDone(task, ok) {
  if (!task) return;
  const ws = wsInit();
  const pid = String(task.target_id || "");
  const a = wsEnsureAgent(pid);
  a.taskTitle = String(task.task || a.taskTitle || "Task");
  a.phase = "DONE_CELEBRATE";
  a.phaseTaskId = task.id;
  a.phaseUntil = wsNow() + WS_CFG.doneMs;
  a.state = "IDLE_DESK"; // will be set back properly below
  a.pose = ok ? "happy" : "sad";
  wsSetBubble(a, ok ? "Done ✓" : "Blocked", WS_CFG.doneMs);
  a._doneOk = !!ok;
  a._reportAfter = wsNow() + WS_CFG.doneMs;
  // remove any pending delegation for same task
  ws.delegationQ = (ws.delegationQ || []).filter(x => !(x.taskId === task.id && x.step !== "DONE"));
  ws._doneQueue = ws._doneQueue || [];
  const critical = !ok || !!task.critical || String(task.priority || "").toLowerCase() === "critical";
  ws._doneQueue.push({ taskId: task.id, pid, ok: !!ok, critical, until: wsNow() + WS_CFG.doneMs + WS_CFG.reportMs + (critical ? 2200 : 0), reportAt: wsNow() + WS_CFG.doneMs, title: String(task.task || "Task") });
}

function wsProcessDelegation(now) {
  const ws = wsInit();
  const mgr = wsManager();
  // process active done reports
  const dq = ws._doneQueue || [];
  for (let i = dq.length - 1; i >= 0; i--) {
    const d = dq[i];
    const a = wsEnsureAgent(d.pid);
    if (now >= d.reportAt && !d._reported) {
      d._reported = true;
      a.phase = "REPORTING";
      a.phaseUntil = d.until;
      a._criticalReport = !!d.critical;
      // report pulse toward manager (visual line) + bubble
      wsSetCallFx(d.pid, mgr?.id || "pixi", d.ok ? "report" : "fail");
      wsSetBubble(a, d.ok ? (d.critical ? "Critical report" : "Reported ✓") : "Critical: need help", 1600);
      // Only critical/failure may approach manager room; normal reports use the call/pulse only.
      if (d.critical && !wsIsManager(d.pid)) {
        wsGoTo(a, "managerDesk", "critical_report"); // routes to door for non-manager
      }
    }
    if (now >= d.until) {
      a.phase = ""; a.phaseTaskId = "";
      a._afterArrive = null;
      // return to real state
      if (wsHasWork(d.pid)) { a.state = "WORKING"; a.pose = "side"; }
      else {
        const desk = wsPoint("desk", d.pid);
        if (wsAtPoint(a, desk, 4)) { a.state = "IDLE_DESK"; a.pose = "idle"; a.x = desk.x; a.y = desk.y; a.room = desk.room; a.nextAmbient = now + wsRand(2000, 5000); }
        else { wsGoTo(a, "desk", "return"); }
      }
      dq.splice(i, 1);
    }
  }
  ws._doneQueue = dq;

  // delegation queue (one active at a time, but we allow parallel targets? spec says queue calls so each plays properly)
  if (!ws.delegationQ.length) { ws.delegationBusy = false; ws.callFx = null; return; }
  const item = ws.delegationQ[0];
  const target = wsEnsureAgent(item.targetId);
  const mgrA = mgr ? wsEnsureAgent(mgr.id) : null;
  // timeout/failsafe
  if (now - item.started > 15000) { ws.delegationQ.shift(); ws.delegationBusy = false; ws.callFx = null; target.phase = ""; return; }

  if (item.step === "CALL") {
    ws.delegationBusy = true;
    if (mgrA) { mgrA.pose = "side"; mgrA.seatAction = "call"; mgrA.seatUntil = now + 1000; wsSetBubble(mgrA, "📞 calling…", 1200); }
    wsSetCallFx(mgr?.id || item.sourceId, item.targetId, "call");
    target.phase = "NOTICED";
    target.phaseTaskId = item.taskId;
    target.taskTitle = item.title;
    if (now >= item.stepUntil) { item.step = "NOTICE"; item.stepUntil = now + WS_CFG.noticeMs; }
    return;
  }
  if (item.step === "NOTICE") {
    wsSetBubble(target, "📞 incoming!", WS_CFG.noticeMs);
    target.pose = "surprised";
    // stop ambient/social/break and prepare to return
    if (target.state === "SOCIAL") { target.socialWith = ""; }
    if (now >= item.stepUntil) {
      const desk = wsPoint("desk", target.id);
      if (wsAtPoint(target, desk, 4)) { item.step = "ACK"; item.stepUntil = now + WS_CFG.ackMs; }
      else {
        item.step = "RETURN"; item.stepUntil = now + 8000;
        if (!(target.state === "WALKING" && target.target === "desk")) wsGoTo(target, "desk", "called");
      }
    }
    return;
  }
  if (item.step === "RETURN") {
    wsSetBubble(target, "📞 coming!", 900);
    const desk = wsPoint("desk", target.id);
    if (wsAtPoint(target, desk, 3)) {
      target.x = desk.x; target.y = desk.y; target.room = desk.room; target.path = []; target.target = null;
      item.step = "ACK"; item.stepUntil = now + WS_CFG.ackMs;
      return;
    }
    // walk back visibly (direct path, avoids waypoint edge cases)
    target.state = "WALKING";
    target.target = "desk";
    const dx = desk.x - target.x, dy = desk.y - target.y;
    const dist = Math.sqrt(dx*dx + dy*dy) || 1;
    const spd = 2.2; // percent per tick (~visible walk)
    if (dist <= spd) { target.x = desk.x; target.y = desk.y; target.room = desk.room; target.path = []; }
    else { target.x += (dx / dist) * spd; target.y += (dy / dist) * spd; target.dir = dx < -0.1 ? -1 : 1; target.walkFrame = ((target.walkFrame||0)+1) % WS_WALK_FRAMES.length; target.pose = WS_WALK_FRAMES[target.walkFrame]; }
    if (now >= item.stepUntil) { // failsafe
      target.x = desk.x; target.y = desk.y; target.room = desk.room; target.path = []; target.target = null;
      item.step = "ACK"; item.stepUntil = now + WS_CFG.ackMs;
    }
    return;
  }
  if (item.step === "ACK") {
    target.state = "WORKING";
    target.pose = "side";
    wsSetBubble(target, wsPick(["Got it!", "On it!", "On it ✓"]), WS_CFG.ackMs);
    wsSetCallFx(null, null, null);
    if (mgrA && mgrA.seatAction === "call") { mgrA.seatAction = "monitor"; wsSetBubble(mgrA, "delegated ✓", 900); mgrA.pose = "idle"; }
    if (now >= item.stepUntil) {
      target.phase = ""; target.phaseTaskId = "";
      ws.delegationQ.shift();
      ws.delegationBusy = false;
      // small gap before next call is natural because next item will start on next tick
    }
    return;
  }
}

function wsSetCallFx(fromId, toId, kind) {
  const ws = wsInit();
  if (!fromId || !toId || !kind) { ws.callFx = null; return; }
  ws.callFx = { fromId, toId, kind, until: wsNow() + 1400 };
}


function wsFormatClock() {
  const d = new Date();
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}
function wsDayFactor() {
  const h = new Date().getHours() + new Date().getMinutes()/60;
  // 0 night .. 1 day
  if (h >= 7 && h <= 17) return 1;
  if (h >= 18 && h <= 20) return 0.6;
  if (h >= 5 && h < 7) return 0.5;
  return 0.25;
}

function renderWorkspace() {
  const host = $("#workspace-scene");
  if (!host) return;
  wsInit();
  const people = S.personas || [];
  const manager = wsManager();
  const workers = people.filter(p => !manager || p.id !== manager.id);
  const roomCount = wsRoomCount();
  const roomPage = wsRoomPage();
  const slotsPerRoom = wsOpenSlotsPerRoom();
  const pageWorkers = workers.slice(roomPage * slotsPerRoom, roomPage * slotsPerRoom + slotsPerRoom);
  const visiblePeople = [manager, ...pageWorkers].filter(Boolean);
  const sig = JSON.stringify({ v: 4, page: roomPage, rooms: roomCount, ids: people.map(p=>p.id), mgr: manager?.id || "", names: people.map(p=>p.name), colors: people.map(p=>p.color), roles: people.map(p=>p.role||"") });
  // full rebuild only when structure changed
  if (host.dataset.sig === sig && host.querySelector(".ws-stage")) { wsRenderDynamic(); return; }
  host.dataset.sig = sig;

  // ensure agent states
  for (const p of people) { const a = wsEnsureAgent(p.id); const desk = wsPoint("desk", p.id); if (a.state !== "WALKING" && a.state !== "BREAK" && a.state !== "SOCIAL" && !a.phase) { a.x = desk.x; a.y = desk.y; a.room = desk.room; } }

  const desks = Array.from({ length: slotsPerRoom }).map((_, slot) => {
    const p = pageWorkers[slot] || null;
    const col = slot % 2;
    const row = Math.floor(slot / 2);
    const xs = [28, 62];
    const ys = [42, 68];
    const desk = { x: xs[col] ?? 28, y: ys[row] ?? 68 };
    const seat = { seatX: "50%", seatY: "28px", characterOffsetX: "0px", characterOffsetY: "0px", depthLayer: 3 };
    if (!p) {
      return `<div class="ws-desk-unit vacant" data-desk-slot="${slot}" style="left:${desk.x}%;top:${desk.y}%;--c:#68808a">
      <div class="ws-chair-prop" aria-hidden="true"><span class="ws-chair-back"></span><span class="ws-chair-seat"></span></div>
      <div class="ws-desk-prop" aria-hidden="true">
        <div class="ws-monitor-prop"><span class="ws-screen"><i></i><i></i><i></i></span><b class="ws-mon-stand"></b></div>
        <span class="ws-lamp-prop"><i></i></span>
        <span class="ws-plant-prop"><i></i><i></i><b></b></span>
        <div class="ws-desk-surface">
          <span class="ws-keyboard-prop"></span>
          <span class="ws-mouse-prop"></span>
          <span class="ws-mug-prop"></span>
          <span class="ws-papers-prop"></span>
        </div>
        <div class="ws-nameplate vacant" aria-label="Vacant desk">
          <i class="ws-status-dot free"></i>
          <span class="ws-nameplate-text">Vacant<small class="ws-role">No character</small></span>
        </div>
      </div>
    </div>`;
    }
    const pid = p.id;
    const name = p.name || pid;
    const role = p.monitor_enabled ? "System Monitor" : (p.role || "Teammate");
    const color = wsColor(p);
    return `<div class="ws-desk-unit" data-desk="${escapeHtml(pid)}" style="left:${desk.x}%;top:${desk.y}%;--c:${escapeHtml(color)}">
      <div class="ws-chair-prop" aria-hidden="true"><span class="ws-chair-back"></span><span class="ws-chair-seat"></span></div>
      <div class="ws-seat-slot" data-seat="${escapeHtml(pid)}" data-seat-owner="${escapeHtml(pid)}" data-seat-x="${seat.seatX}" data-seat-y="${seat.seatY}" data-char-ox="${seat.characterOffsetX}" data-char-oy="${seat.characterOffsetY}" data-depth="${seat.depthLayer}" style="left:${seat.seatX};bottom:${seat.seatY};--ox:${seat.characterOffsetX};--oy:${seat.characterOffsetY};z-index:${seat.depthLayer};" aria-hidden="true"></div>
      <div class="ws-desk-prop" aria-hidden="true">
        <div class="ws-monitor-prop"><span class="ws-screen"><i></i><i></i><i></i></span><b class="ws-mon-stand"></b></div>
        <span class="ws-lamp-prop"><i></i></span>
        <span class="ws-plant-prop"><i></i><i></i><b></b></span>
        <div class="ws-desk-surface">
          <span class="ws-keyboard-prop"></span>
          <span class="ws-mouse-prop"></span>
          <span class="ws-mug-prop"></span>
          <span class="ws-papers-prop"></span>
        </div>
        <div class="ws-nameplate" data-char="${escapeHtml(pid)}" title="Open chat with ${escapeHtml(name)}">
          <i class="ws-status-dot" data-dot="${escapeHtml(pid)}"></i>
          <span class="ws-nameplate-text">${escapeHtml(name)}<small class="ws-role">${escapeHtml(role)}</small></span>
          <span class="ws-task-mini" data-taskmini="${escapeHtml(pid)}"></span>
        </div>
      </div>
    </div>`;
  }).join("");

  const managerName = manager ? (manager.name || manager.id) : "Manager";
  const managerId = manager?.id || "pixi";
  host.innerHTML = `
    <div class="ws-topbar">
      <div class="ws-brand">
        <span class="ws-brand-dot" aria-hidden="true"></span>
        <b>Character Workspace</b>
        <em id="ws-counters">${workers.length ? "0 working · " + workers.length + " free" : "No teammates yet"}</em>
      </div>
      <div class="ws-topbar-right">
        <span class="ws-clock" id="ws-clock" title="Office clock">${wsFormatClock()}</span>
        <div class="ws-legend" aria-hidden="true">
          <span><i class="ws-lg working"></i>Working</span>
          <span><i class="ws-lg free"></i>Free</span>
        </div>
      </div>
    </div>
    <div class="ws-floor" id="ws-floor">
      <div class="ws-room ws-room-open" aria-label="Open workspace">
        <div class="ws-wall-top"></div>
        <div class="ws-zone-label"><span>Open Workspace</span><small id="ws-open-sub"></small></div>
        <button type="button" class="ws-room-arrow left" id="ws-room-prev" title="Previous room" aria-label="Previous room">&#9664;</button>
        <button type="button" class="ws-room-arrow right" id="ws-room-next" title="Next room" aria-label="Next room">&#9654;</button>
        <span class="ws-room-count" id="ws-room-label">Room ${roomPage + 1} / ${roomCount}</span>
        <div class="ws-floor-carpet"></div>
        <div class="ws-whiteboard" aria-hidden="true"><span class="ws-wb-title">TASK BOARD</span><i></i><i></i><i></i></div>
        <div class="ws-printer" aria-hidden="true"><span class="ws-printer-top"></span><span class="ws-printer-slot"></span></div>
        <div class="ws-filing" aria-hidden="true"><i></i><i></i><i></i></div>
        ${desks}
      </div>
      <div class="ws-room ws-room-manager" aria-label="Manager room">
        <div class="ws-glass-wall" aria-hidden="true"><span class="ws-glass-door" aria-hidden="true"><b>MANAGER</b></span></div>
        <div class="ws-zone-label"><span>Manager Room</span><small>${escapeHtml(managerName)}</small></div>
        <div class="ws-floor-wood"></div>
        <div class="ws-mgr-window" aria-hidden="true"><i></i><i></i><i></i><span class="ws-window-light" id="ws-window-light"></span></div>
        <div class="ws-bookshelf" aria-hidden="true"><span></span><span></span><span></span></div>
        <div class="ws-wall-clock" id="ws-wall-clock" aria-hidden="true"><b></b><i></i></div>
        <div class="ws-mgr-desk-unit" data-desk="${escapeHtml(managerId)}" style="--c:${escapeHtml(manager ? wsColor(manager) : "#7dd3fc")}">
          <div class="ws-chair-prop mgr"><span class="ws-chair-back"></span><span class="ws-chair-seat"></span><span class="ws-chair-arms"></span></div>
          <div class="ws-seat-slot mgr" data-seat="${escapeHtml(managerId)}" data-seat-owner="${escapeHtml(managerId)}" data-seat-x="50%" data-seat-y="30px" data-char-ox="0px" data-char-oy="0px" data-depth="3" style="left:50%;bottom:30px;--ox:0px;--oy:0px;z-index:3;" aria-hidden="true"></div>
          <div class="ws-desk-prop mgr" aria-hidden="true">
            <div class="ws-monitor-prop lg"><span class="ws-screen"><i></i><i></i><i></i><i></i></span><b class="ws-mon-stand"></b></div>
            <span class="ws-lamp-prop on"><i></i></span>
            <div class="ws-desk-surface">
              <span class="ws-keyboard-prop"></span>
              <span class="ws-mouse-prop"></span>
              <span class="ws-mug-prop"></span>
              <span class="ws-papers-prop"></span>
            </div>
            <div class="ws-nameplate mgr" data-char="${escapeHtml(managerId)}" title="Open chat with ${escapeHtml(managerName)}">
              <span class="ws-crown">★</span>
              <i class="ws-status-dot" data-dot="${escapeHtml(managerId)}"></i>
              <span class="ws-nameplate-text">${escapeHtml(managerName)}<small class="ws-role">Manager</small></span>
              <span class="ws-task-mini" data-taskmini="${escapeHtml(managerId)}"></span>
            </div>
          </div>
        </div>
        <div class="ws-plant-big" aria-hidden="true"><i></i><i></i><i></i><b></b></div>
      </div>
      <div class="ws-room ws-room-lounge" aria-label="Lounge">
        <div class="ws-zone-label"><span>Lounge</span><small>break area</small></div>
        <div class="ws-floor-rug"></div>
        <div class="ws-couch" aria-hidden="true"><i></i><i></i><i></i><b></b></div>
        <div class="ws-coffee-table" aria-hidden="true"><span class="ws-mug-prop small"></span></div>
        <div class="ws-cooler" aria-hidden="true"><i></i><b></b></div>
        <div class="ws-coffee-machine" aria-hidden="true"><i></i><b></b></div>
        <div class="ws-plant-prop lounge" aria-hidden="true"><i></i><i></i><b></b></div>
        <div class="ws-art" aria-hidden="true"><i></i><i></i></div>
      </div>
      <div class="ws-hallway" aria-hidden="true"><span class="ws-hall-label">hallway</span><div class="ws-floor-tile"></div></div>
      <svg class="ws-fx-layer" id="ws-fx-layer" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true"></svg>
      <div class="ws-stage" id="ws-stage">
        ${visiblePeople.map(p => {
          const a = wsEnsureAgent(p.id);
          const desk = wsPoint("desk", p.id);
          return `<button type="button" class="ws-agent" data-agent="${escapeHtml(p.id)}" data-char="${escapeHtml(p.id)}" style="left:${desk.x}%;top:${desk.y}%;--c:${escapeHtml(wsColor(p))}" title="${escapeHtml(p.name || p.id)}">
            <span class="ws-agent-shadow"></span>
            <img src="${wsPoseUrl(p.id, "idle")}" alt="" draggable="false" />
            <span class="ws-agent-tag">${escapeHtml(p.name || p.id)}</span>
            <span class="ws-call-icon" data-call="${escapeHtml(p.id)}"></span>
          </button>`;
        }).join("")}
      </div>
      <div class="ws-bubble-layer" id="ws-bubble-layer">
        ${visiblePeople.map(p => `<div class="ws-bubble-slot" data-bubble="${escapeHtml(p.id)}"></div>`).join("")}
      </div>
    </div>`;

  const prev = host.querySelector("#ws-room-prev");
  const next = host.querySelector("#ws-room-next");
  if (prev) prev.onclick = (e) => { e.preventDefault(); e.stopPropagation(); const ws = wsInit(); ws.roomPage = Math.max(0, wsRoomPage() - 1); host.dataset.sig = ""; renderWorkspace(); };
  if (next) next.onclick = (e) => { e.preventDefault(); e.stopPropagation(); const ws = wsInit(); ws.roomPage = Math.min(wsRoomCount() - 1, wsRoomPage() + 1); host.dataset.sig = ""; renderWorkspace(); };
  wsRenderDynamic();
  // The office floor was just rebuilt: keep an open embedded app clipped to it.
  mountWorldAppHostForMode();
  if (WORLD_APP.app) scheduleWorldAppLayout();
}


function wsRenderDynamic() {
  const host = $("#workspace-scene");
  if (!host || !host.querySelector(".ws-stage")) return;
  const ws = wsInit();
  const people = S.personas || [];
  const manager = wsManager();
  const workers = people.filter(p => !manager || p.id !== manager.id);
  const now = wsNow();

  // counters (real state)
  let working = 0;
  for (const p of workers) { if (wsHasWork(p.id)) working++; }
  const free = Math.max(0, workers.length - working);
  const counters = host.querySelector("#ws-counters");
  if (counters) counters.textContent = workers.length ? `${working} working · ${free} free` : "No teammates yet";
  const sub = host.querySelector("#ws-open-sub");
  if (sub) sub.textContent = workers.length ? `${working} working · ${free} free` : "empty";
  const roomLabel = host.querySelector("#ws-room-label");
  if (roomLabel) roomLabel.textContent = `Room ${wsRoomPage() + 1} / ${wsRoomCount()}`;
  const clock = host.querySelector("#ws-clock");
  if (clock) clock.textContent = wsFormatClock();
  const wallClock = host.querySelector("#ws-wall-clock");
  if (wallClock) { wallClock.title = wsFormatClock(); const h = new Date().getHours()%12; const m = new Date().getMinutes(); wallClock.style.setProperty("--hc", `${h*30 + m*0.5}deg`); wallClock.style.setProperty("--mc", `${m*6}deg`); }

  // day/night light
  const df = wsDayFactor();
  const floor = host.querySelector("#ws-floor");
  if (floor) { floor.style.setProperty("--day", String(df.toFixed(2))); floor.dataset.time = df < 0.4 ? "night" : (df < 0.75 ? "evening" : "day"); }

  // per-agent
  for (const p of people) {
    const a = wsEnsureAgent(p.id);
    const el = host.querySelector(`.ws-agent[data-agent="${CSS.escape(p.id)}"]`);
    if (!el) continue;
    const hasWork = wsHasWork(p.id);
    const isMgr = wsIsManager(p.id);
    const walking = a.state === "WALKING";
    const deskPt = wsPoint("desk", p.id);
    // Seated = pinned to workstation seat anchor (IDLE/WORKING at desk). Only WALKING moves on floor.
    // This keeps characters anchored to their own chair/desk and prevents drift.
    const atDesk = !walking && (a.state === "WORKING" || a.state === "IDLE_DESK" || wsAtPoint(a, deskPt, 4));
    const seatSlot = host.querySelector(`.ws-seat-slot[data-seat="${CSS.escape(p.id)}"]`);
    const stage = host.querySelector("#ws-stage");

    if (atDesk && seatSlot) {
      // Mount inside the desk unit's seat anchor: chair (z1) < character (slot z3) < desk front (z6).
      if (el.parentElement !== seatSlot) seatSlot.appendChild(el);
      el.style.left = "";
      el.style.top = "";
      el.style.zIndex = "";
      // keep logical coords synced to actual visual seat anchor (for FX lines / state)
      const floorEl = host.querySelector("#ws-floor");
      if (floorEl) {
        const fr = floorEl.getBoundingClientRect();
        const sr = seatSlot.getBoundingClientRect();
        if (fr.width > 0 && fr.height > 0) {
          a.x = ((sr.left - fr.left) / fr.width) * 100;
          a.y = ((sr.top - fr.top) / fr.height) * 100;
        } else { a.x = deskPt.x; a.y = deskPt.y; }
      } else { a.x = deskPt.x; a.y = deskPt.y; }
      a.room = deskPt.room;
    } else {
      // Walking / explicit movement: floor overlay with y-sort.
      if (stage && el.parentElement !== stage) stage.appendChild(el);
      el.style.left = a.x + "%";
      el.style.top = a.y + "%";
      el.style.zIndex = String(100 + Math.round(a.y));
    }

    el.classList.toggle("walking", walking);
    el.classList.toggle("working", hasWork || a.state === "WORKING");
    el.classList.toggle("sitting", !!atDesk);
    el.classList.toggle("manager", isMgr);
    el.classList.toggle("on-break", a.state === "BREAK");
    el.classList.toggle("at-desk", !!atDesk);
    el.dataset.state = a.state;
    // flip
    const img = el.querySelector("img");
    if (img) {
      // Office mode seated: stable seated pose (no standing idle/walk-in-place/drift).
      let seatedPose = "side";
      if (a.phase === "DONE_CELEBRATE") seatedPose = "happy";
      else if (a.phase === "NOTICE") seatedPose = "surprised";
      else if (a.phase === "ACK") seatedPose = "happy";
      const pose = walking ? (a.pose || "walk1") : seatedPose;
      a.pose = pose;
      const src = wsPoseUrl(p.id, pose);
      if (img.dataset.src !== src) { img.dataset.src = src; img.src = src; }
      // seated sprites stay front-facing/stable at their workstation
      if (atDesk) img.style.transform = "scaleX(1)";
      else img.style.transform = a.dir < 0 ? "scaleX(-1)" : "scaleX(1)";
    }
    // tag
    const tag = el.querySelector(".ws-agent-tag");
    if (tag) { tag.textContent = (p.name || p.id) + (hasWork ? " · working" : ""); }

    // bubble / thought ? pinned above the character's head and follows movement
    const bubbleSlot = host.querySelector(`.ws-bubble-slot[data-bubble="${CSS.escape(p.id)}"]`);
    if (bubbleSlot) {
      let bText = a.bubble && now <= a.bubbleUntil ? a.bubble : "";
      let bKind = a.bubbleKind || "say";
      if (!bText) a.bubbleKind = "";
      if (hasWork && !bText) { /* show task bubble as normal thought */ }
      if (a.phase === "DONE_CELEBRATE") bKind = "done";
      if (a.phase === "REPORTING") bKind = "report";
      if (bText) {
        bubbleSlot.innerHTML = `<div class="ws-float-bubble ${bKind}">${escapeHtml(bText)}</div>`;
        bubbleSlot.classList.add("show");
      } else {
        // show task thought if working
        if (hasWork) {
          const task = wsCurrentTask(p.id);
          const title = wsTruncate(task?.task || a.taskTitle || "Working...", 54);
          const msg = wsTruncate(task?.message || "", 42);
          bubbleSlot.innerHTML = `<div class="ws-thought"><span class="ws-thought-dot"></span><span class="ws-thought-text">${escapeHtml(title)}</span>${msg ? `<small>${escapeHtml(msg)}</small>` : ``}</div>`;
          bubbleSlot.classList.add("show");
        } else {
          bubbleSlot.innerHTML = ""; bubbleSlot.classList.remove("show");
        }
      }
      if (bubbleSlot.classList.contains("show")) {
        const floorEl = host.querySelector("#ws-floor");
        if (floorEl) {
          const fr = floorEl.getBoundingClientRect();
          const ar = el.getBoundingClientRect();
          if (fr.width > 0 && fr.height > 0 && ar.width > 0) {
            const bw = bubbleSlot.offsetWidth || 180;
            const bh = bubbleSlot.offsetHeight || 40;
            const cx = ar.left + ar.width / 2 - fr.left;
            // Sprite is bottom-aligned in .ws-agent; top of the head is the sprite top + a few px.
            const spriteTop = ar.top + Math.max(0, ar.height - ar.width);
            const headTop = spriteTop - fr.top + 4;
            const left = Math.min(Math.max(cx, bw / 2 + 6), Math.max(bw / 2 + 6, fr.width - bw / 2 - 6));
            // CSS uses translate(-50%,-100%), so `top` is the bubble's bottom edge.
            const bottom = Math.max(bh + 6, headTop - 2);
            bubbleSlot.style.left = `${left}px`;
            bubbleSlot.style.top = `${bottom}px`;
          }
        }
      }
    }

    // desk status
    const dot = host.querySelector(`.ws-status-dot[data-dot="${CSS.escape(p.id)}"]`);
    if (dot) { dot.classList.toggle("busy", hasWork); dot.classList.toggle("free", !hasWork); }
    const mini = host.querySelector(`.ws-task-mini[data-taskmini="${CSS.escape(p.id)}"]`);
    if (mini) { mini.textContent = hasWork ? wsTruncate(wsCurrentTask(p.id)?.task || a.taskTitle || "working", 28) : ""; mini.classList.toggle("show", hasWork); }
    const mon = host.querySelector(`[data-desk="${CSS.escape(p.id)}"] .ws-monitor-prop, .ws-mgr-desk-unit[data-desk="${CSS.escape(p.id)}"] .ws-monitor-prop`);
    if (mon) mon.classList.toggle("on", hasWork || a.seatAction === "type" || a.seatAction === "typing");

    // call icon
    const callEl = host.querySelector(`.ws-call-icon[data-call="${CSS.escape(p.id)}"]`);
    if (callEl) {
      const ws = S.ws || {};
      const fx = ws.callFx;
      const isTarget = fx && fx.toId === p.id && (fx.kind === "call");
      const isCaller = fx && fx.fromId === p.id && fx.kind === "call";
      const isReport = fx && fx.toId === p.id && fx.kind === "report";
      callEl.className = "ws-call-icon" + (isTarget ? " ring" : isCaller ? " call" : isReport ? " report" : "");
      callEl.textContent = isTarget ? "!" : isCaller ? "📞" : isReport ? "✓" : "";
    }
  }

  // call fx line
  const fx = (S.ws || {}).callFx;
  const svg = host.querySelector("#ws-fx-layer");
  if (svg) {
    if (fx && fx.until > now) {
      const fromA = (S.ws.agents || {})[fx.fromId];
      const toA = (S.ws.agents || {})[fx.toId];
      if (fromA && toA) {
        svg.innerHTML = `<line x1="${fromA.x}" y1="${fromA.y}" x2="${toA.x}" y2="${toA.y}" class="ws-call-line ${fx.kind}" />`;
        svg.style.opacity = "1";
      }
    } else {
      if (fx && fx.until <= now) S.ws.callFx = null;
      svg.innerHTML = ""; svg.style.opacity = "0";
    }
  }
}

function wsDebugMenu() {
  const workers = (S.personas || []).filter(p => !wsIsManager(p.id));
  const target = workers[0] || (S.personas || [])[0];
  if (!target) { toast("No character to delegate to.", "bad"); return; }
  const name = prompt("Debug delegate to which character?", target.name || target.id);
  if (!name) return;
  const who = (S.personas || []).find(p => (p.name || "").toLowerCase() === name.toLowerCase() || p.id === name.toLowerCase());
  if (!who) { toast("Character not found: " + name, "bad"); return; }
  const task = prompt("Task title:", "Prepare a quick status summary");
  if (task === null) return;
  debugDelegate(who.name || who.id, task || "Test task");
}

window.debugDelegate = function debugDelegate(name, taskTitle) {
  const ws = wsInit();
  const who = (S.personas || []).find(p => (p.name || "").toLowerCase() === String(name).toLowerCase() || p.id === String(name).toLowerCase());
  if (!who) { console.warn("debugDelegate: character not found", name); return { ok: false, error: "not found" }; }
  const mgr = wsManager();
  const fakeId = "dbg-" + Math.random().toString(36).slice(2, 9);
  const task = {
    id: fakeId, task: String(taskTitle || "Debug task"), status: "running",
    target_id: who.id, target_name: who.name, source_id: mgr?.id || "pixi", source_name: mgr?.name || "Pixi",
    origin_name: mgr?.name || "Pixi",
    message: "Working on it...", created_at: Date.now()/1000, started_at: Date.now()/1000,
  };
  // Use the same event path as real tasks so workspace anim + chat + voice report all work.
  try { handleCharacterTask({ type: "character.task", event: "started", task: { ...task } }); } catch (e) { console.warn(e); }
  toast(`Debug: delegated to ${who.name}`, "ok");
  // auto-complete after a bit unless real system does
  setTimeout(() => {
    const t = (S.tasks || []).find(x => x.id === fakeId);
    if (t && (t.status === "running" || t.status === "queued")) {
      const doneTask = {
        ...t,
        status: "done",
        finished_at: Date.now()/1000,
        reply: `${who.name} here. I finished the debug task: ${t.task}. Everything looks good.`,
      };
      try { handleCharacterTask({ type: "character.task", event: "done", task: doneTask }); } catch(e) { console.warn(e); }
    }
  }, 8000);
  return { ok: true, taskId: fakeId, target: who.id };
};

window.wsDebugState = function wsDebugState() { return JSON.parse(JSON.stringify(S.ws || {})); };


function renderPersonas() {
  const strip = $("#persona-strip-list");
  if (!strip) return;
  strip.innerHTML = "";
  for (const p of S.personas) {
    const b = document.createElement("button");
    const working = activeTasksFor(p.id).length > 0;
    const isMgr = p.id === S.managerId || !!p.is_manager;
    b.className = "persona" + (p.id === S.personaId ? " active" : "") + (p.avatar_img ? " has-img" : "")
      + (working ? " working" : "") + (isMgr ? " manager" : "");
    b.style.setProperty("--persona-color", p.color || "#22d3ee");
    b.style.color = p.color || "#22d3ee";
    if (p.avatar_img) b.innerHTML = avatarImg(avatarFace(p.avatar_img), "avatar-img");
    else b.textContent = p.avatar || (p.name || "?")[0];
    if (isMgr) {
      const crown = document.createElement("span");
      crown.className = "persona-crown";
      crown.textContent = "★";
      crown.title = "Manager";
      b.appendChild(crown);
    }
    if (working) {
      const dot = document.createElement("span");
      dot.className = "persona-working-dot";
      b.appendChild(dot);
    }
    const active = activeTaskFor(p.id);
    b.title = p.name || p.id;
    b.onclick = () => selectPersona(p.id);
    b.ondblclick = () => openPersonaEditor(p);
    strip.appendChild(b);
  }
  renderWorkspace();
  requestAnimationFrame(syncPersonaStripNav);
  setTimeout(syncPersonaStripNav, 60);
}

function syncPersonaStripNav() {
  const list = $("#persona-strip-list");
  const prev = $("#persona-prev");
  const next = $("#persona-next");
  if (!list || !prev || !next) return;
  if (!list.clientWidth) { requestAnimationFrame(syncPersonaStripNav); return; }
  const overflow = list.scrollWidth > list.clientWidth + 4;
  prev.hidden = !overflow;
  next.hidden = !overflow;
}

async function selectPersona(id, activate = true) {
  const p = S.personas.find(x => x.id === id);
  if (!p) return;
  if (activate) {
    try { await api(`/api/personas/${id}/activate`, { method: "POST" }); } catch { /* switch locally anyway */ }
    S.personas.forEach(x => { x.is_active = x.id === id ? 1 : 0; });
  }
  S.personaId = id;
  S.typingNodes[id] = [];
  applyPersona(p, { speak: false, chatIntro: !!activate });
  renderPersonas();
  renderTaskPanel();
  await Promise.allSettled([loadHistory(), loadMemory(), loadNotes(), loadWorld(), loadTasks()]);
}

async function enterApp(message = "", opts = {}) {
  S.needsSetup = false;
  $("#lock").classList.add("hidden");
  $("#onboard").classList.add("hidden");
  $("#app").classList.remove("hidden");
  const ribbon = $("#app-ribbon");
  if (ribbon) {
    ribbon.scrollTop = 0;
    requestAnimationFrame(() => { ribbon.scrollTop = 0; });
  }
  try {
    await loadState();
  } catch { /* state is best-effort */ }
  if (!S.token && !S.appLock) S.token = sessionStorage.getItem("pixi_token") || "local";
  applyPersona(S.personas.find(p => p.id === S.personaId));
  await Promise.allSettled([loadHistory(), loadWorld(), loadNotifications(), loadSkills(), loadNotes(), loadTools(), loadTasks()]);
  connectWs();
  connectWsWhatsApp();
  startClock();
  startMediaPolling();
  clearInterval(S.taskTimer);
  S.taskTimer = setInterval(() => {
    if ((S.tasks || []).some(t => t.status === "queued" || t.status === "running")) renderTaskPanel();
    for (const el of $$("[data-task-elapsed]")) {
      const t = (S.tasks || []).find(x => x.id === el.dataset.taskElapsed);
      if (t) el.textContent = taskElapsedText(t);
    }
  }, 1000);
  clearInterval(S.wsWalkTimer); S.wsWalkTimer = null;
  clearInterval(S.wsRoamTimer); S.wsRoamTimer = null;
  renderWorkspace();
  wsStartWalkTick();
  if (message) toast(message, "ok");
  greetOnStartup(opts.greetName || "").catch(() => {});
}

// Startup / unlock welcome: the manager character speaks a fast local status
// briefing. Hardware, connections and time/weather are composed by small
// backend workers (no opencode/LLM round-trip). Speech stays in the normal
// queue so voice or text input interrupts it via stopSpeech().
function managerStyleFor(persona) {
  const blob = ["id", "name", "role", "tagline", "system_prompt", "skillset"]
    .map(k => String(persona?.[k] || "")).join(" ").toLowerCase();
  if (/(mission control|butler|precise|composed|systems\/operator|operator|jarvis)/.test(blob)) return "precise";
  if (/(gentle|nurturing|soft|empathetic|emotionally aware|steady voice)/.test(blob)) return "gentle";
  if (/(bright|energetic|creative|upbeat)/.test(blob)) return "bright";
  return "warm";
}

function fallbackManagerGreeting(persona, who) {
  const name = String(persona?.name || "PIXI").trim() || "PIXI";
  const style = managerStyleFor(persona);
  const addr = who ? `, ${who}` : "";
  if (style === "precise") return `${name} online. Welcome back${addr}. All local systems are responding. Standing by.`;
  if (style === "gentle") return `Welcome back${addr}. ${name} here. I'm right here with you.`;
  if (style === "bright") return `Hey${addr}, ${name} here! Everything's up and running.`;
  return `${name} here. Welcome back${addr}. I'm ready when you are.`;
}

async function greetOnStartup(greetName = "") {
  const inputSeq = S.inputSeq;
  const seq = ++S.startupGreetingSeq;
  const manager = (S.personas || []).find(p => p.id === S.managerId)
    || (S.personas || []).find(p => p.is_manager)
    || (S.personas || []).find(p => p.id === S.personaId)
    || (S.personas || [])[0]
    || { voice_id: "pixi", name: "PIXI" };
  const qs = new URLSearchParams();
  const who = String(greetName || S.userName || "").trim();
  if (who) qs.set("name", who);
  if (S.weatherTemp != null) qs.set("weather_temp", String(S.weatherTemp));
  if (S.weatherCode != null) qs.set("weather_code", String(S.weatherCode));
  let data = null;
  try {
    data = await api(`/api/greeting/startup?${qs.toString()}`);
  } catch { /* fall back to a manager-toned local line below */ }
  // Only a real voice/text input cancels the greeting while it is loading.
  if (seq !== S.startupGreetingSeq || inputSeq !== S.inputSeq) return;
  // If the session was rejected/locked while loading, don't speak over the lock screen.
  if (!S.token && S.appLock) return;
  let spoken = stringOrEmpty(data?.text);
  let speaker = manager;
  if (data?.manager_id) {
    speaker = (S.personas || []).find(p => p.id === data.manager_id) || manager;
  }
  // Trust the backend's manager voice id if the local persona list is stale.
  if (data?.voice_id && (!speaker.voice_id || speaker.voice_id !== data.voice_id)) {
    speaker = { ...speaker, voice_id: data.voice_id };
  }
  if (!spoken) spoken = fallbackManagerGreeting(speaker, who);
  setCharacterPose("happy", spoken.slice(0, 80));
  speak(spoken, speaker);
}

function stringOrEmpty(v) {
  return typeof v === "string" ? v.trim() : "";
}

/* ------------------------------------------------------------------ */
/* chat */
/* ------------------------------------------------------------------ */
function addMessage(role, text, meta = "", personaOverride = null, extraClass = "") {
  const box = $("#messages");
  if (!box) return null;
  box.querySelector(".welcome")?.remove();
  const wrap = document.createElement("div");
  wrap.className = "msg " + role + (extraClass ? " " + extraClass : "");
  const p = personaOverride || S.personas.find(x => x.id === S.personaId);
  wrap.dataset.personaId = p?.id || S.personaId || "";
  const badge = document.createElement("div");
  badge.className = "badge" + (role !== "user" && p?.avatar_img ? " has-img" : "");
  if (role === "user") badge.textContent = "YOU";
  else {
    badge.innerHTML = p?.avatar_img ? avatarImg(avatarFace(p.avatar_img), "avatar-img") : escapeHtml(p?.avatar || p?.name?.[0] || "P");
    if (p?.color && role !== "user") badge.style.color = p.color;
  }
  const body = document.createElement("div");
  body.className = "body";
  if (extraClass.includes("task-notify")) {
    const label = document.createElement("div");
    label.className = "task-note-label";
    label.textContent = `${p?.name || "Character"} - task update`;
    label.style.color = p?.color || "var(--accent)";
    body.appendChild(label);
  }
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
  box.appendChild(wrap);
  scrollBottom();
  return wrap;
}

function ensureTypingBadge(wrap, pid) {
  const badge = wrap.querySelector(".badge");
  const p = (S.personas || []).find(x => x.id === pid);
  if (!badge || !p) return;
  badge.classList.toggle("has-img", !!p.avatar_img);
  if (p.avatar_img) badge.innerHTML = avatarImg(avatarFace(p.avatar_img), "avatar-img");
  else badge.textContent = p.avatar || (p.name || "P")[0];
  badge.style.color = p.color || "var(--accent)";
  wrap.dataset.personaId = pid;
}

function addTyping(pid = S.personaId) {
  if (S.personaId !== pid) return null;
  const box = $("#messages");
  if (!box) return null;
  box.querySelector(".welcome")?.remove();
  const wrap = document.createElement("div");
  wrap.className = "msg assistant typing-wrap";
  wrap.innerHTML = `<div class="badge">...</div><div class="body"><div class="bubble"><span class="typing"><i></i><i></i><i></i></span></div></div>`;
  ensureTypingBadge(wrap, pid);
  box.appendChild(wrap);
  scrollBottom();
  return wrap;
}

function renderPendingTyping() {
  const pid = S.personaId;
  const count = S.pending?.[pid] || 0;
  if (!count) return;
  S.typingNodes[pid] = S.typingNodes[pid] || [];
  const have = S.typingNodes[pid].filter(n => n && n.isConnected).length;
  for (let i = have; i < count; i++) {
    const node = addTyping(pid);
    if (node) S.typingNodes[pid].push(node);
  }
}

function finishPendingTyping(pid) {
  if (S.pending) {
    S.pending[pid] = Math.max(0, (S.pending[pid] || 0) - 1);
    if (!S.pending[pid]) delete S.pending[pid];
  }
  const list = S.typingNodes?.[pid] || [];
  const node = list.shift();
  if (node && node.isConnected) node.remove();
  else if (S.personaId === pid) {
    const candidates = $$("#messages .typing-wrap").filter(el => el.dataset.personaId === pid);
    candidates[candidates.length - 1]?.remove();
  }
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

// Pending multimodal attachments (images + docs) for the next chat turn
let pendingAttachments = [];

function renderAttachmentChips() {
  const bar = $("#chat-attachments");
  if (!bar) return;
  bar.innerHTML = "";
  if (!pendingAttachments.length) {
    bar.classList.add("hidden");
    return;
  }
  bar.classList.remove("hidden");
  for (const att of pendingAttachments) {
    const chip = document.createElement("div");
    chip.className = "attach-chip";
    if (att.kind === "image" && att.data_url) {
      const img = document.createElement("img");
      img.src = att.data_url;
      img.alt = att.name;
      chip.appendChild(img);
    }
    const label = document.createElement("span");
    label.textContent = att.name || "file";
    label.title = att.name || "file";
    chip.appendChild(label);
    const rm = document.createElement("button");
    rm.type = "button";
    rm.textContent = "×";
    rm.title = "Remove attachment";
    rm.onclick = () => {
      pendingAttachments = pendingAttachments.filter((x) => x.id !== att.id);
      renderAttachmentChips();
    };
    chip.appendChild(rm);
    bar.appendChild(chip);
  }
}

async function uploadChatFiles(fileList) {
  const files = Array.from(fileList || []).slice(0, 4);
  if (!files.length) return;
  for (const f of files) {
    if (pendingAttachments.length >= 4) {
      toast("Up to 4 attachments per message.", "warn");
      break;
    }
    const fd = new FormData();
    fd.append("file", f);
    try {
      const headers = {};
      if (S.token) headers["X-Pixi-Token"] = S.token;
      const resp = await fetch("/api/chat/attach", { method: "POST", headers, body: fd });
      const data = await resp.json();
      if (data && data.ok && data.attachment) {
        pendingAttachments.push(data.attachment);
        renderAttachmentChips();
      } else {
        toast("Could not attach " + f.name + ": " + (data?.detail || "failed"), "bad");
      }
    } catch (err) {
      toast("Upload failed for " + f.name, "bad");
    }
  }
}

async function sendText(text, voiceMood = null) {
  text = (text || "").trim();
  const attachmentsToSend = pendingAttachments.slice();
  if (!text && !attachmentsToSend.length) return;
  if (!text) text = "Please analyze the attached file(s).";
  // Interrupt any ongoing speech/queued TTS when user gives a new input.
  S.inputSeq++;
  stopSpeech();
  pendingAttachments = [];
  renderAttachmentChips();
  const pid = S.personaId;
  const senderPersona = S.personas.find(x => x.id === pid) || null;
  const displayMsg = attachmentsToSend.length
    ? `${text}\n[Attached: ${attachmentsToSend.map(a => a.name).join(", ")}]`
    : text;
  addMessage("user", displayMsg);
  $("#text").value = "";
  autosize();
  S.pending[pid] = (S.pending[pid] || 0) + 1;
  const typing = addTyping(pid);
  if (typing) (S.typingNodes[pid] = S.typingNodes[pid] || []).push(typing);
  let pendingDone = false;
  const finishPending = () => {
    if (pendingDone) return;
    pendingDone = true;
    finishPendingTyping(pid);
  };
  $("#orb").classList.add("listening");
  try {
    // Decider: let PIXI's routing brain classify the message (visual,
    // WhatsApp incl. implicit "tell Ali I'll be late", Spotify, PC control,
    // task or chat) and pass that hint to the chat pipeline.
    let routeHint = "";
    if (!attachmentsToSend.length) {
      try {
        const routeRes = await api("/api/route", { method: "POST", body: JSON.stringify({ text }) });
        routeHint = routeRes.route || "";
        if (routeHint === "visual") {
          finishPending();
          if (S.personaId === pid) addMessage("assistant", "Sending this to the Visual session...", "", senderPersona);
          await loadVisual(text);
          return;
        }
      } catch (_) { /* fall back to normal chat */ }
    }
    const res = await api("/api/chat", {
      method: "POST",
      body: JSON.stringify({
        text,
        persona_id: pid,
        lang: S.lang,
        voice_mood: voiceMood || undefined,
        route: routeHint || undefined,
        attachments: attachmentsToSend.length ? attachmentsToSend : undefined,
      }),
    });
    finishPending();
    const resPid = res.persona_id || pid;
    const resPersona = S.personas.find(x => x.id === resPid) || res.persona || senderPersona;
    if (S.personaId === resPid) {
      if (res.tools?.length) {
        for (const t of res.tools.slice(-3)) {
          const tName = typeof t === "string" ? t : (t?.tool || t?.name || "task");
          const ok = typeof t === "string" ? !res.error : (t?.result?.ok !== false);
          setTicker(`${tName}  /  ${ok ? "done" : "failed"}`);
          logEvent(`${tName} ${ok ? "done" : "failed"}`);
        }
      }
      const assigned = res.assigned_to
        ? (S.personas.find(x => x.id === res.assigned_to)?.name || res.assigned_to)
        : "";
      const metaParts = [res.model || "offline"];
      if (assigned) metaParts.push(`assigned / ${assigned}${res.task_status === "queued" ? " queued" : ""}`);
      metaParts.push(new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }));
      if (Array.isArray(res.team_turns) && res.team_turns.length > 1) {
        const ts = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
        for (const t of res.team_turns) {
          const tp = S.personas.find(x => x.id === t.persona_id) || t.persona || resPersona;
          addMessage("assistant", t.reply || "(no reply)", `${t.name || tp?.name || "Teammate"} / ${t.model || res.model || "personaplex"} / ${ts}`, tp);
        }
      } else {
        addMessage("assistant", res.reply || "(no reply)", metaParts.join(" / "), resPersona);
      }
      if (res.error) toast(`OpenCode: ${res.error}`, "bad");
      if (res.mood) setMood(res.mood);
      const moodPose = {
        happy: "happy", excited: "happy", playful: "happy",
        sad: "sad", tired: "sleep",
        stressed: "side", anxious: "side", frustrated: "side",
        angry: "surprised", curious: "surprised",
      }[res.mood?.label];
      const replyText = (res.reply || "").toLowerCase();
      const pose = moodPose || (/error|failed|sorry|cannot|can't/.test(replyText) ? "sad" : /done|ready|great|success|nice|good|happy|perfect/.test(replyText) ? "happy" : /wow|surpris|whoa|oh!/.test(replyText) ? "surprised" : /checking|looking|let me|working|hmm/.test(replyText) ? "side" : "idle");
      setCharacterPose(pose, (res.reply || "").split(/[.!?\n]/)[0].slice(0, 70));
    } else {
      // The user switched to another character while this reply was pending.
      // Notify without disturbing the current chat, and speak in this character's voice when their turn comes.
      toast(`${resPersona?.name || "Character"}: ${(res.reply || "").slice(0, 140)}`, "ok");
    }
    if (Array.isArray(res.team_turns) && res.team_turns.length > 1) {
      speakSequence(res.team_turns);
    } else if (res.reply) {
      speak(res.reply, resPersona);
    }
    loadMemory();
    loadNotes();
    loadWorld();
    loadTools();
  } catch (err) {
    finishPending();
    if (S.personaId === pid) {
      addMessage("assistant", "I hit an error: " + err.message, "", senderPersona);
    }
    toast(err.message, "bad");
  } finally {
    finishPending();
    $("#orb").classList.remove("listening");
  }
}

async function talk(button, mode = "hold") {
  // Opening mic / starting voice input interrupts any character speech.
  S.inputSeq++;
  stopSpeech();
  if (S.busy) {
    if (mode === "space" && S.micStop) S.micStop();
    return;
  }
  if (!navigator.mediaDevices?.getUserMedia) return toast("Microphone not available.", "bad");
  // Voice input preempts running automation immediately (before transcription).
  notifyAutomationInterrupt();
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
    // Give the recogniser a moment to deliver its final result before falling
    // back to server-side transcription.
    await new Promise(r => setTimeout(r, 250));
  }
  const browserText = (speech?.text() || "").trim();
  const browserConfidence = speech?.confidence?.();
  setTicker("checking voiceprint...");
  $("#vc-label").textContent = "Verifying voiceprint and transcribing...";
  const form = new FormData();
  form.append("audio", blob, "voice.wav");
  form.append("persona_id", S.personaId || "");
  form.append("lang", S.lang);
  form.append("browser_text", browserText);
  if (browserConfidence != null) form.append("browser_confidence", String(browserConfidence));
  const check = await apiForm("/api/chat/voice", form);
  $("#orb").classList.remove("listening");
  $("#vc-label").textContent = "Opening the voice channel...";
  if (!check.ok) {
    setTicker("");
    const why = check.reason || "";
    if (why === "no_models") {
      toast("No voiceprint yet. Add one in Settings, then spoken commands will work. Typing always works.", "bad");
    } else if (why === "silent" || why === "no_speech") {
      toast("I didn't hear any speech in that recording. Try again or type it.", "bad");
    } else if (why === "too_short") {
      toast("That recording was too short. Hold a little longer and try again.", "bad");
    } else if (why === "too_long") {
      toast("That recording was too long. Try a shorter command.", "bad");
    } else if (["empty_audio", "corrupted_audio", "unsupported_audio", "invalid_audio", "bad_audio"].includes(why)) {
      toast("I couldn't read that audio. Please try recording again.", "bad");
    } else {
      toast("Voice not recognized - ignored (background speaker).", "bad");
    }
    return;
  }
  const text = (check.text || browserText || "").trim();
  if (!text) {
    setTicker("");
    const why = check.stt_error || "";
    if (why === "rate_limited") {
      toast("Voice verified, but transcription is rate-limited right now. Type it instead.", "bad");
    } else if (why === "no_key") {
      toast("Voice verified, but speech-to-text is not configured. Type it instead.", "bad");
    } else if (why === "silent") {
      toast("Voice verified, but I didn't hear anything. Try again or type it.", "bad");
    } else {
      toast("Verified, but speech-to-text found nothing. Try again or type it.", "bad");
    }
    return;
  }
  setTicker("");
  if (check.mood) setMood(check.mood);
  if (check.needs_confirmation) {
    const pid = S.personaId;
    const speaker = (S.personas || []).find(x => x.id === pid) || null;
    const prompt = check.confirm_prompt || "I'm not sure I heard that correctly. Please repeat or confirm before I act on it.";
    addMessage("assistant", prompt, "voice confirmation needed", speaker);
    toast("Command not executed - please repeat or confirm.", "bad");
    return;
  }
  sendText(text, check.mood);
}

async function loadHistory() {
  const pid = S.personaId;
  if (!pid) return;
  try {
    const res = await api(`/api/history?persona_id=${encodeURIComponent(pid)}&limit=40`);
    if (S.personaId !== pid) return;
    const msgs = res.messages || [];
    const box = $("#messages");
    box.innerHTML = "";
    S.typingNodes[pid] = [];
    const visibleMsgs = msgs.filter(m => m && (m.role === "user" || m.role === "assistant"));
    if (!visibleMsgs.length) {
      box.innerHTML = `<div class="welcome"><div class="hello">Hey.</div><p class="muted">I'm here. Ask me anything, or just say "open Chrome".</p></div>`;
    } else {
      const p = S.personas.find(x => x.id === pid) || null;
      for (const m of visibleMsgs) addMessage(m.role === "assistant" ? "assistant" : "user", m.text, "", p);
    }
    renderPendingTyping();
  } catch { /* ignore */ }
}

async function loadTasks() {
  if (!S.token && S.appLock) return;
  try {
    const res = await api("/api/tasks?limit=80");
    if (Array.isArray(res.tasks)) {
      const dbg = (S.tasks || []).filter(t => String(t.id || "").startsWith("dbg-") && (t.status === "queued" || t.status === "running"));
      S.tasks = res.tasks;
      for (const t of dbg) { if (!S.tasks.find(x => x.id === t.id)) S.tasks.unshift(t); }
    }
  } catch { /* ignore */ }
  renderPersonas();
  renderTaskPanel();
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

function renderMemoryGrowth(g) {
  if (!g) return;
  const title = $("#memory-growth-title");
  const level = $("#memory-growth-level");
  const fill = $("#memory-growth-fill");
  const meta = $("#memory-growth-meta");
  const traits = $("#memory-growth-traits");
  if (title) title.textContent = g.stage_title || "New companion";
  if (level) level.textContent = `Level ${g.level ?? 1}`;
  if (fill) fill.style.width = `${Math.max(0, Math.min(100, Number(g.progress || 0)))}%`;
  const bar = fill?.parentElement;
  if (bar) {
    bar.setAttribute("aria-valuenow", String(Math.round(Number(g.progress || 0))));
    bar.title = g.next_xp > g.xp
      ? `${Math.max(0, Number(g.next_xp) - Number(g.xp))} XP to the next stage`
      : "Highest stage reached";
  }
  if (meta) {
    const parts = [
      `${g.interactions ?? 0} interactions`,
      `${g.memories ?? 0} memories`,
    ];
    if (g.next_xp > g.xp) parts.push(`${Math.max(0, Number(g.next_xp) - Number(g.xp))} XP to next stage`);
    else parts.push("highest stage reached");
    meta.textContent = parts.join(" · ");
  }
  if (traits) {
    const t = g.traits || {};
    const labels = [
      ["preferences", "preferences"],
      ["projects", "projects"],
      ["promises", "promises"],
      ["events", "events"],
      ["calendar_events", "calendar"],
      ["identity", "about you"],
      ["lessons", "insights"],
    ];
    const chips = labels.filter(([k]) => Number(t[k] || 0) > 0)
      .map(([k, label]) => `<span class="memory-trait">${escapeHtml(label)}<b>${Number(t[k] || 0)}</b></span>`);
    traits.innerHTML = chips.join("");
  }
}

const MEMORY_CATEGORY_LABELS = {
  semantic: "Fact",
  episodic: "Event",
  procedural: "How-to",
  prospective: "Promise",
  working: "Working",
};
const MEMORY_PROVENANCE_LABELS = {
  explicit: "Explicit",
  extracted: "Extracted",
  inferred: "AI-inferred \u00b7 unconfirmed",
  imported: "Imported",
};

function renderEmbedInfo(info) {
  const el = $("#memory-embed-info");
  const btn = $("#memory-reindex");
  if (!el) return;
  if (!info) { el.textContent = ""; return; }
  const backend = info.backend === "sentence-transformers"
    ? "Sentence Transformers"
    : (info.backend === "local-hash" ? "local hashing" : "off");
  const active = Number(info.active_memories ?? 0);
  const embedded = Number(info.embedded_memories ?? 0);
  let text = `Embeddings: ${backend} \u00b7 ${embedded}/${active} indexed`;
  if (info.backend === "local-hash") text += " (built-in fallback)";
  if (info.error && !info.available) text += ` \u00b7 ${info.error}`;
  el.textContent = text;
  if (btn) {
    btn.disabled = !info.available || embedded >= active;
    btn.title = info.available
      ? "Index memories that do not have a vector yet"
      : "Embeddings unavailable";
  }
}

async function loadMemory(query = "") {
  if (!S.token) return [];
  try {
    const cat = $("#memory-category-filter")?.value || "";
    const archived = !!$("#memory-show-archived")?.checked;
    const superseded = !!$("#memory-show-superseded")?.checked;
    let url = `/api/memory?persona_id=${encodeURIComponent(S.personaId || "")}&q=${encodeURIComponent(query)}&limit=200&include_archived=${archived}&include_superseded=${superseded}`;
    if (cat) url += `&category=${encodeURIComponent(cat)}`;
    const res = await api(url);
    renderStats(res.stats);
    renderMemoryGrowth(res.growth);
    renderEmbedInfo(res.embeddings);
    const cal = res.calendar || {};
    const calBtn = $("#memory-calendar-sync");
    if (calBtn) {
      calBtn.disabled = !cal.connected;
      calBtn.title = cal.connected
        ? "Import important upcoming calendar events"
        : "Connect Google Calendar to import events";
    }
    const items = res.memories || [];
    const list = $("#memory-list");
    if (list) {
      list.innerHTML = "";
      if (!items.length) {
        const q = (query || "").trim();
        const cat = $("#memory-category-filter")?.value || "";
        list.innerHTML = `<p class="muted small">${q || cat
          ? "No memories match this search or filter."
          : "No memories yet. Keep chatting — PIXI learns preferences, people, projects, promises and important calendar events automatically. You can also add one with +."}</p>`;
      } else {
        for (const m of items) {
          const el = document.createElement("div");
          const isArchived = !!Number(m.archived);
          const isSuperseded = m.superseded_by != null && m.superseded_by !== "";
          el.className = "memory-item" + (isArchived ? " is-archived" : "");
          const catKey = m.category || "semantic";
          const catLabel = MEMORY_CATEGORY_LABELS[catKey] || catKey;
          const provKey = m.provenance || "extracted";
          const provLabel = MEMORY_PROVENANCE_LABELS[provKey] || provKey;
          const tags = Array.isArray(m.tags) ? m.tags : [];
          const badges = [
            `<span class="mem-badge cat">${escapeHtml(catLabel)}</span>`,
            `<span class="mem-badge ${escapeHtml(provKey)}">${escapeHtml(provLabel)}</span>`,
            `<span>${escapeHtml(m.kind || "fact")}</span>`,
            `<span>imp ${Number(m.importance || 0).toFixed(1)}</span>`,
            `<span>conf ${Number(m.confidence ?? 0).toFixed(1)}</span>`,
            `<span>${escapeHtml(fmtTime(m.created_at))}</span>`,
          ];
          if (isArchived) badges.push(`<span class="mem-badge archived">archived</span>`);
          if (isSuperseded) badges.push(`<span class="mem-badge superseded">superseded \u2192 #${escapeHtml(String(m.superseded_by))}</span>`);
          el.innerHTML = `<div class="kind">${badges.join("")}</div>
            <div class="mem-text">${escapeHtml(m.text)}</div>
            ${m.summary && m.summary !== m.text ? `<div class="muted small">${escapeHtml(m.summary)}</div>` : ""}
            ${tags.length ? `<div class="mem-tags">#${tags.map(t => escapeHtml(String(t))).join(" #")}</div>` : ""}
            <div class="mem-actions">
              <button class="up" title="Increase importance">+ imp</button>
              <button class="down" title="Decrease importance">\u2212 imp</button>
              ${isArchived
                ? `<button class="restore" title="Restore memory">Restore</button>`
                : `<button class="archive" title="Archive (kept, hidden from recall)">Archive</button>`}
              <button class="del danger" title="Delete permanently">Delete</button>
            </div>`;
          const refresh = async () => {
            await loadMemory($("#memory-search").value.trim());
            loadNotes();
          };
          el.querySelector(".up").onclick = async () => {
            await api(`/api/memory/${m.id}/importance`, { method: "POST", body: JSON.stringify({ delta: 0.1 }) });
            refresh();
          };
          el.querySelector(".down").onclick = async () => {
            await api(`/api/memory/${m.id}/importance`, { method: "POST", body: JSON.stringify({ delta: -0.1 }) });
            refresh();
          };
          const archiveBtn = el.querySelector(".archive");
          if (archiveBtn) {
            archiveBtn.onclick = async () => {
              await api(`/api/memory/${m.id}/archive`, { method: "POST", body: JSON.stringify({ reason: "archived from memory panel" }) });
              refresh();
            };
          }
          const restoreBtn = el.querySelector(".restore");
          if (restoreBtn) {
            restoreBtn.onclick = async () => {
              await api(`/api/memory/${m.id}`, { method: "PATCH", body: JSON.stringify({ archived: false }) });
              refresh();
            };
          }
          el.querySelector(".del").onclick = async () => {
            await api(`/api/memory/${m.id}`, { method: "DELETE" });
            refresh();
          };
          list.appendChild(el);
        }
      }
    }
    const notes = items.filter(m => (m.kind || "") === "note" && !Number(m.archived));
    renderNotes(notes);
    if (res.stats) $("#node-memory-count").textContent = res.stats.memories ?? 0;
    return items;
  } catch (err) {
    const list = $("#memory-list");
    if (list) list.innerHTML = `<p class="muted small">Could not load memories: ${escapeHtml(err?.message || "unknown error")}</p>`;
    return [];
  }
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

async function syncMemoryCalendar() {
  const btn = $("#memory-calendar-sync");
  if (btn?.classList.contains("is-busy")) return;
  btn?.classList.add("is-busy");
  try {
    const res = await api("/api/memory/calendar/sync", {
      method: "POST",
      body: JSON.stringify({ persona_id: S.personaId || "" }),
    });
    if (!res.ok) {
      toast(res.error || "Calendar is not connected.", "bad");
      return;
    }
    const bits = [`${res.created || 0} new`, `${res.updated || 0} updated`];
    if (res.skipped) bits.push(`${res.skipped} skipped`);
    toast(`Calendar memories synced: ${bits.join(", ")}.`, "ok");
    await loadMemory($("#memory-search")?.value.trim() || "");
  } catch (err) {
    toast(err.message, "bad");
  } finally {
    btn?.classList.remove("is-busy");
  }
}

async function reflectMemory() {
  const btn = $("#memory-reflect");
  if (btn?.classList.contains("is-busy")) return;
  btn?.classList.add("is-busy");
  try {
    const res = await api("/api/memory/reflect", {
      method: "POST",
      body: JSON.stringify({ persona_id: S.personaId || "", use_llm: true }),
    });
    if (res.stored) toast(`Reflected on recent chats: ${res.stored} new insight${res.stored === 1 ? "" : "s"} learned.`, "ok");
    else toast(res.note || "Reflected — nothing new to add yet.", "ok");
    await loadMemory($("#memory-search")?.value.trim() || "");
  } catch (err) {
    toast(err.message, "bad");
  } finally {
    btn?.classList.remove("is-busy");
  }
}

async function compressMemory() {
  try {
    const res = await api("/api/memory/chunk?keep_last=40&refresh_sessions=true", { method: "POST" });
    const nSessions = (res.sessions?.created || []).length;
    const nCleared = (res.sessions?.cleared || []).length;
    const extra = nSessions ? ` Fresh sessions ready (${nSessions} context/rules files, ${nCleared} session ids reset).` : "";
    toast(`Compressed ${res.chunked || 0} old turns into ${res.stored || 0} memories.${extra}`, "ok");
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

async function runMonitorNow() {
  try {
    const res = await api("/api/monitor/run", { method: "POST" });
    if (res.enabled === false) toast("Background monitoring is disabled.", "bad");
    else toast(`Proactive check complete: ${res.created || 0} new, ${res.suppressed || 0} held.`, "ok");
    await Promise.allSettled([loadNotifications(), loadWorld()]);
  } catch (err) { toast(err.message, "bad"); }
}

async function updateNotification(id, action) {
  try {
    await api(`/api/monitor/notifications/${encodeURIComponent(id)}/${action}`, { method: "POST" });
    await loadNotifications();
  } catch (err) { toast(err.message, "bad"); }
}

async function loadNotifications() {
  if (!S.token) return;
  const list = $("#proactive-list");
  if (!list) return;
  try {
    const res = await api("/api/monitor/notifications?status=pending&limit=20");
    const items = Array.isArray(res.notifications) ? res.notifications : [];
    const count = $("#proactive-count");
    if (count) count.textContent = String(res.pending ?? items.length);
    list.innerHTML = "";
    if (!items.length) {
      list.innerHTML = `<div class="proactive-empty">Nothing needs your attention right now.</div>`;
      return;
    }
    for (const n of items) {
      const el = document.createElement("div");
      const prio = String(n.priority || "normal").toLowerCase();
      el.className = `proactive-item priority-${prio}`;
      const when = n.created_at ? new Date(Number(n.created_at) * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "";
      const reason = n.reason ? `<div class="proactive-item-reason">${escapeHtml(n.reason)}${when ? "  /  " + escapeHtml(when) : ""}</div>` : (when ? `<div class="proactive-item-reason">${escapeHtml(when)}</div>` : "");
      el.innerHTML = `<div class="proactive-item-head"><span class="p-source">${escapeHtml(n.source || "monitor")}</span><span class="p-priority">${escapeHtml(prio)}</span></div>
        <div class="proactive-item-msg">${escapeHtml(n.message || "")}</div>
        ${reason}
        <div class="proactive-item-actions">
          <button class="btn ghost tiny" type="button" data-ack>Got it</button>
          <button class="btn ghost tiny" type="button" data-dismiss>Dismiss</button>
        </div>`;
      el.querySelector("[data-ack]").onclick = () => updateNotification(n.id, "ack");
      el.querySelector("[data-dismiss]").onclick = () => updateNotification(n.id, "dismiss");
      list.appendChild(el);
    }
  } catch { /* notifications are best-effort */ }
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
      try { out = JSON.stringify(JSON.parse(t.execution_result || t.output || "{}"), null, 0).slice(0, 260); } catch { out = t.execution_result || t.output || ""; }
      const risk = t.risk ? ` / ${t.risk}` : "";
      const perm = t.permission || t.decision || "";
      const ver = t.verification_status || "";
      const approval = t.approval_status && t.approval_status !== "not_required" ? ` / approval: ${t.approval_status}` : "";
      el.innerHTML = `<span class="tool-name">${escapeHtml(t.tool)}</span><span class="tool-status status-${escapeHtml(ver || t.status || "")}">${escapeHtml(t.status || "")}${ver && ver !== t.status ? ` / verified: ${escapeHtml(ver)}` : ""}</span>`
        + `<div class="tool-meta muted small">${escapeHtml(perm)}${escapeHtml(risk)}${escapeHtml(approval)}${t.request_id ? ` / req ${escapeHtml(String(t.request_id).slice(0, 8))}` : ""}</div>`
        + `<pre>${escapeHtml(out)}</pre>`
        + (t.error ? `<div class="tool-error small">${escapeHtml(t.error)}</div>` : "");
      list.appendChild(el);
    }
  } catch { /* ignore */ }
}

/* ------------------------------------------------------------------ */
/* visual hub (Three.js via OpenCode secondary session) */
/* ------------------------------------------------------------------ */
S.visualItems = S.visualItems || [];
S.visualIndex = Number.isFinite(S.visualIndex) ? S.visualIndex : -1;
S.visualPending = S.visualPending || 0;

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

function updateVisualNav() {
  const items = S.visualItems || [];
  const n = items.length;
  const idx = S.visualIndex;
  const counter = $("#hub-counter");
  const prev = $("#hub-prev");
  const next = $("#hub-next");
  if (counter) {
    const item = n > 0 && idx >= 0 ? items[idx] : null;
    counter.textContent = item ? `#${String(item.id || "").slice(0, 6)}  ·  ${idx + 1} / ${n}` : "";
    counter.classList.toggle("show", !!item);
  }
  if (prev) prev.classList.toggle("show", n > 1 && idx > 0);
  if (next) next.classList.toggle("show", n > 1 && idx >= 0 && idx < n - 1);
}

function showVisualIndex(idx) {
  const items = S.visualItems || [];
  if (!items.length) {
    S.visualIndex = -1;
    renderVisualHtml("");
    updateVisualNav();
    return;
  }
  const clamped = Math.max(0, Math.min(idx, items.length - 1));
  S.visualIndex = clamped;
  const item = items[clamped];
  renderVisualHtml(item?.html || "");
  const vid = item?.id ? `#${String(item.id).slice(0, 6)}` : "";
  $("#hub-title").textContent = item?.html ? `Visual ${vid}` : "Visual sandbox";
  $("#hub-caption").textContent = item?.prompt || "Ask Vega below for a Three.js visual; select any visual and ask for changes to edit that one.";
  $("#hub-engine").textContent = item?.html ? "vega / three.js" : "ready";
  updateVisualNav();
}

async function refreshVisualGallery(select = null) {
  try {
    const res = await api("/api/visual/list");
    S.visualItems = Array.isArray(res.items) ? res.items : [];
    if (!S.visualItems.length) {
      S.visualIndex = -1;
      renderVisualHtml("");
      updateVisualNav();
      return;
    }
    if (select === true) {
      S.visualIndex = S.visualItems.length - 1;
    } else if (typeof select === "string" && select) {
      const found = S.visualItems.findIndex(it => String(it.id) === select);
      S.visualIndex = found >= 0 ? found : S.visualIndex;
      if (S.visualIndex < 0) S.visualIndex = S.visualItems.length - 1;
    } else if (S.visualIndex < 0) {
      S.visualIndex = S.visualItems.length - 1;
    } else if (S.visualIndex >= S.visualItems.length) {
      S.visualIndex = S.visualItems.length - 1;
    }
    showVisualIndex(S.visualIndex);
  } catch (e) {
    // ignore gallery refresh errors
  }
}

async function loadVisual(prompt) {
  prompt = (prompt || "").trim();
  if (!prompt) return;
  const activeId = S.visualItems?.[S.visualIndex]?.id || "";
  S.visualPending = (S.visualPending || 0) + 1;
  $("#hub-engine").textContent = "generating...";
  $("#hub-caption").textContent = prompt;
  $("#hub-result").textContent = S.visualPending > 1 ? `Queued (${S.visualPending} pending)...` : "Vega is working on the visual...";
  try {
    const start = await api("/api/visual", { method: "POST", body: JSON.stringify({ prompt, visual_id: activeId }) });
    if (start.html) { // backward compat
      await refreshVisualGallery(true);
      $("#hub-result").textContent = "";
      return;
    }
    const jobId = start.job_id;
    if (!jobId) throw new Error("No visual job started.");
    const deadline = Date.now() + 420000;
    const startedAt = Date.now();
    while (Date.now() < deadline) {
      await new Promise(r => setTimeout(r, 1500));
      const st = await api(`/api/visual/status?job_id=${encodeURIComponent(jobId)}`);
      if (st.status === "queued") {
        $("#hub-result").textContent = "Queued for Vega...";
        $("#hub-engine").textContent = "queued";
        continue;
      }
      if (st.status === "running") {
        const secs = Math.max(1, Math.round((Date.now() - startedAt) / 1000));
        $("#hub-result").textContent = `Vega is working on the visual... (${secs}s)`;
        $("#hub-engine").textContent = "generating...";
        continue;
      }
      if (st.status === "done") {
        S.visualPending = Math.max(0, (S.visualPending || 1) - 1);
        await refreshVisualGallery(st.item_id || true);
        $("#hub-result").textContent = S.visualPending > 0 ? `Still generating ${S.visualPending} more...` : "";
        setTicker(`visual  /  ${prompt.slice(0, 48)}`);
        logEvent(`visual  /  ${prompt.slice(0, 48)}`);
        return;
      }
      if (st.status === "error") {
        throw new Error(st.error || "Visual generation failed.");
      }
    }
    throw new Error("Visual generation timed out.");
  } catch (err) {
    S.visualPending = Math.max(0, (S.visualPending || 1) - 1);
    $("#hub-engine").textContent = S.visualItems?.length ? "vega / three.js" : "error";
    $("#hub-result").textContent = err.message || "Visual generation failed.";
    toast(err.message, "bad");
  }
}

async function discardVisual() {
  try {
    await api("/api/visual", { method: "POST", body: JSON.stringify({ reset: true, prompt: "" }) });
  } catch (e) { /* ignore */ }
  S.visualItems = [];
  S.visualIndex = -1;
  S.visualPending = 0;
  renderVisualHtml("");
  $("#hub-title").textContent = "Visual sandbox";
  $("#hub-caption").textContent = "Ask Vega below for a Three.js visual; select any visual and ask for changes to edit that one.";
  $("#hub-result").textContent = "";
  $("#hub-engine").textContent = "ready";
  $("#hub-input").value = "";
  updateVisualNav();
  setTicker("visual  /  cleared");
}

function bindHubGestures() { /* no-op: Three.js iframe handles interaction */ }

/* ------------------------------------------------------------------ */
/* settings + personas editors */
/* ------------------------------------------------------------------ */
const PENCIL_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M4 20h4l10.5-10.5a2.1 2.1 0 0 0-3-3L5 17v3Z"/><path d="M13.5 6.5l3 3"/></svg>';
const TRASH_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16"/><path d="M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/><path d="M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12"/><path d="M10 11v6M14 11v6"/></svg>';

function renderIdentityList(box, items, kind, subFn) {
  if (!box) return;
  box.innerHTML = "";
  if (!items.length) {
    box.innerHTML = `<p class="muted small">${kind === "voice" ? "No voice profiles yet." : "No face profiles enrolled yet."}</p>`;
    return;
  }
  for (const item of items) {
    const el = document.createElement("div");
    el.className = "profile-row";
    el.innerHTML = `<div class="profile-info"><b>${escapeHtml(item.name)}</b><span class="muted small">${escapeHtml(subFn(item))}</span></div>
      <div class="profile-actions">
        <button class="icon-btn tiny-btn" type="button" data-rename title="Rename" aria-label="Rename">${PENCIL_SVG}</button>
        <button class="icon-btn tiny-btn danger" type="button" data-delete title="Delete" aria-label="Delete">${TRASH_SVG}</button>
      </div>`;
    el.querySelector("[data-rename]").onclick = () => openIdentityModal(kind, item);
    el.querySelector("[data-delete]").onclick = async () => {
      const what = kind === "voice" ? "voiceprint samples" : "face templates";
      if (!confirm(`Delete "${item.name}"? This removes its ${what}.`)) return;
      try {
        await api(`/api/${kind}/${item.id}`, { method: "DELETE" });
        toast("Deleted.", "ok");
        await loadState().catch(() => {});
        await openSettings();
      } catch (err) { toast(err.message, "bad"); }
    };
    box.appendChild(el);
  }
}

let identityEdit = null;

function openIdentityModal(kind, item) {
  identityEdit = { kind, item };
  const isVoice = kind === "voice";
  $("#identity-title").textContent = isVoice ? "Edit voice profile" : "Edit face profile";
  $("#identity-sub").textContent = isVoice
    ? "Rename this voiceprint or add fresh samples to strengthen it."
    : "Rename this face profile or add more angles to the template set.";
  $("#identity-name").value = item.name || "";
  $("#identity-samples-title").textContent = isVoice ? "Voice samples" : "Face samples";
  $("#identity-samples-count").textContent = isVoice
    ? `${item.samples || 0} samples enrolled`
    : `${item.templates || 0} face template${(item.templates || 0) === 1 ? "" : "s"}`;
  $("#identity-samples-hint").textContent = isVoice
    ? "Record 3 new sentences. They are saved and combined with existing stored samples when available."
    : "Capture 3 angles (straight, slight left, slight right). New angles are appended to the existing face templates.";
  $("#identity-add-btn").textContent = isVoice ? "Record 3 new samples" : "Add face samples";
  const st = $("#identity-status");
  st.textContent = "";
  st.className = "face-status";
  $("#identity-add-btn").disabled = false;
  $("#identity-save").disabled = false;
  $("#identity-modal").classList.remove("hidden");
}

function closeIdentityModal() {
  $("#identity-modal").classList.add("hidden");
  identityEdit = null;
}

async function saveIdentityName() {
  if (!identityEdit) return;
  const name = $("#identity-name").value.trim();
  if (!name) return toast("Name is required.", "bad");
  if (name === identityEdit.item.name) { closeIdentityModal(); return; }
  const btn = $("#identity-save");
  if (btn) btn.disabled = true;
  try {
    await api(`/api/${identityEdit.kind}/${identityEdit.item.id}/rename`, {
      method: "POST",
      body: JSON.stringify({ name }),
    });
    toast("Name updated.", "ok");
    closeIdentityModal();
    await loadState().catch(() => {});
    await openSettings();
  } catch (err) {
    toast(err.message, "bad");
    if (btn) btn.disabled = false;
  }
}

async function addIdentitySamples() {
  if (!identityEdit) return;
  const { kind, item } = identityEdit;
  const btn = $("#identity-add-btn");
  const status = $("#identity-status");
  if (btn) btn.disabled = true;
  if (kind === "voice") {
    try {
      if (status) { status.textContent = "Recording new samples…"; status.className = "face-status"; }
      const samples = await promptVoiceSamples(3);
      if (status) status.textContent = "Training with the new samples…";
      const form = new FormData();
      form.append("name", item.name);
      form.append("profile_id", item.id);
      samples.forEach((s, i) => form.append("files", s, `s${i}.wav`));
      const res = await apiForm("/api/voice/enroll", form);
      if (!res.httpOk || res.ok === false) throw new Error(res.error || res.detail || "Failed to add samples.");
      toast(`Voice samples added (${res.samples ?? "?"} total).`, "ok");
      closeIdentityModal();
      await loadState().catch(() => {});
      await openSettings();
    } catch (err) {
      toast(err.message || "Recording cancelled.", "bad");
      if (btn) btn.disabled = false;
      if (status) { status.textContent = ""; status.className = "face-status"; }
    }
    return;
  }
  // Face: open camera in enroll mode targeting this profile id.
  if (btn) btn.disabled = false;
  const name = item.name;
  const id = item.id;
  closeIdentityModal();
  await openCamera("enroll", name, id);
}

function bindIdentityModal() {
  const m = $("#identity-modal");
  if (!m) return;
  const close = () => closeIdentityModal();
  $("#identity-close").onclick = close;
  $("#identity-cancel").onclick = close;
  $("#identity-save").onclick = saveIdentityName;
  $("#identity-add-btn").onclick = addIdentitySamples;
  $("#identity-name").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); saveIdentityName(); } });
  m.addEventListener("click", (e) => { if (e.target.id === "identity-modal") close(); });
}

let _teachCaptured = [];
let _teachCameraStream = null;

function _renderTeachCaptured() {
  const wrap = $("#teach-capture-thumbs");
  const status = $("#teach-camera-status");
  if (wrap) {
    wrap.innerHTML = "";
    _teachCaptured.forEach((blob, i) => {
      const img = document.createElement("img");
      img.className = "teach-thumb";
      img.src = URL.createObjectURL(blob);
      img.title = `Captured ${i + 1} (click to remove)`;
      img.onload = () => { try { URL.revokeObjectURL(img.src); } catch {} };
      img.onclick = () => { _teachCaptured.splice(i, 1); _renderTeachCaptured(); };
      wrap.appendChild(img);
    });
  }
  if (status && !_teachCameraStream) {
    status.textContent = _teachCaptured.length
      ? `${_teachCaptured.length} captured photo(s) ready. You can also upload files or use a folder path.`
      : "Camera off. You can capture training photos in real time.";
  } else if (status && _teachCameraStream) {
    status.textContent = `Camera live. Captured ${_teachCaptured.length} photo(s).`;
  }
}

async function startTeachCamera() {
  const video = $("#teach-camera-preview");
  const status = $("#teach-camera-status");
  const sel = $("#teach-camera-select");
  if (!navigator.mediaDevices?.getUserMedia) { toast("Camera API not available.", "bad"); return; }
  try {
    if (_teachCameraStream) stopTeachCamera();
    const wanted = (sel?.value || preferredCameraId() || "");
    let stream;
    let chosen = wanted;
    try {
      stream = await acquireCameraStream(chosen, { hd: true });
    } catch (err) {
      if (!chosen) throw err;
      stream = await acquireCameraStream("", { hd: true });
      chosen = "";
      toast("Couldn't open that camera - switched to default.", "bad");
    }
    _teachCameraStream = stream;
    savePreferredCameraId(chosen);
    if (video) { video.srcObject = stream; await video.play().catch(() => {}); }
    if (sel) sel.value = chosen;
    await refreshCameraOptions(chosen);
    if (status) status.textContent = `Camera live. Captured ${_teachCaptured.length} photo(s).`;
  } catch (err) {
    toast("Could not open camera: " + (err.message || err), "bad");
    if (status) status.textContent = "Camera unavailable.";
  }
}

function stopTeachCamera() {
  const video = $("#teach-camera-preview");
  try { (_teachCameraStream?.getTracks?.() || []).forEach(t => t.stop()); } catch {}
  _teachCameraStream = null;
  if (video) { try { video.pause(); } catch {} video.srcObject = null; }
  _renderTeachCaptured();
}

function captureTeachPhoto() {
  const video = $("#teach-camera-preview");
  const status = $("#teach-camera-status");
  if (!video || !video.videoWidth || !_teachCameraStream) {
    toast("Open the camera first.", "bad"); return;
  }
  const c = document.createElement("canvas");
  c.width = video.videoWidth; c.height = video.videoHeight;
  const ctx = c.getContext("2d");
  if (!ctx) return;
  ctx.drawImage(video, 0, 0, c.width, c.height);
  c.toBlob((blob) => {
    if (!blob) return;
    _teachCaptured.push(blob);
    _renderTeachCaptured();
    if (status) status.textContent = `Captured ${_teachCaptured.length} photo(s).`;
  }, "image/jpeg", 0.92);
}

async function loadTaughtObjects() {
  const list = $("#teach-object-list");
  const status = $("#teach-object-status");
  const sel = $("#teach-object-select");
  if (list) list.innerHTML = '<p class="muted small">Loading taught objects...</p>';
  try {
    const rows = await api("/api/ar/objects");
    const items = Array.isArray(rows) ? rows : [];
    if (status) status.textContent = items.length ? `${items.length} taught object${items.length === 1 ? "" : "s"} stored locally.` : "No taught objects yet. Add one with photos.";
    if (sel) {
      sel.innerHTML = items.length
        ? `<option value="">Select a taught object...</option>` + items.map(o => `<option value="${escapeHtml(o.id || "")}">${escapeHtml(o.name || "Unnamed")} (${Number(o.images || o.image_count || 0)} imgs)</option>`).join("")
        : `<option value="">No taught objects yet</option>`;
    }
    if (!list) return;
    list.innerHTML = "";
    if (!items.length) {
      list.innerHTML = '<p class="muted small">No taught objects yet.</p>';
      return;
    }
    for (const obj of items) {
      const row = document.createElement("div");
      row.className = "profile-row";
      const name = escapeHtml(obj.name || "Unnamed");
      const cat = escapeHtml(obj.category || "custom");
      const imgs = Number(obj.images || obj.image_count || 0);
      const embs = Number(obj.embeddings || 0);
      row.innerHTML = `<div class="profile-meta"><b>${name}</b><span class="muted small" style="display:block;margin-top:2px;">${escapeHtml(cat)} &middot; ${imgs} image${imgs===1?"":"s"} &middot; ${embs} embedding${embs===1?"":"s"}</span></div>`;
      const del = document.createElement("button");
      del.className = "btn ghost tiny danger";
      del.type = "button";
      del.textContent = "Delete";
      del.onclick = async () => {
        if (!confirm(`Delete taught object "${obj.name || "object"}"?`)) return;
        try {
          await api(`/api/ar/objects/${encodeURIComponent(obj.id)}`, { method: "DELETE" });
          toast("Object deleted.", "ok");
          await loadTaughtObjects();
        } catch (err) { toast(err.message || "Delete failed", "bad"); }
      };
      row.appendChild(del);
      list.appendChild(row);
    }
  } catch (err) {
    if (status) status.textContent = `Could not load taught objects: ${err.message || err}`;
    if (list) list.innerHTML = "";
  }
}

async function deleteSelectedTaughtObject() {
  const sel = $("#teach-object-select");
  const id = sel?.value || "";
  if (!id) { toast("Select a taught object to delete.", "bad"); return; }
  const name = sel?.options?.[sel.selectedIndex]?.textContent || "object";
  if (!confirm(`Delete taught object "${name}"?`)) return;
  try {
    await api(`/api/ar/objects/${encodeURIComponent(id)}`, { method: "DELETE" });
    toast("Object deleted.", "ok");
    await loadTaughtObjects();
  } catch (err) { toast(err.message || "Delete failed", "bad"); }
}

async function teachObjectFromSettings() {
  const nameEl = $("#teach-object-name");
  const catEl = $("#teach-object-category");
  const descEl = $("#teach-object-description");
  const filesEl = $("#teach-object-files");
  const folderEl = $("#teach-object-folder");
  const status = $("#teach-object-status");
  const name = (nameEl?.value || "").trim();
  const category = (catEl?.value || "custom").trim() || "custom";
  const description = (descEl?.value || "").trim();
  const folderPath = (folderEl?.value || "").trim();
  const files = Array.from(filesEl?.files || []);
  const captured = _teachCaptured.slice();
  if (!name) { toast("Enter an object name first.", "bad"); nameEl?.focus(); return; }
  if (!files.length && !captured.length && !folderPath) {
    toast("Add photos: upload, capture from camera, or provide a folder path.", "bad");
    return;
  }
  const btn = $("#teach-object-save");
  if (btn) { btn.disabled = true; btn.textContent = "Teaching..."; }
  if (status) status.textContent = `Teaching "${name}"...`;
  try {
    const fd = new FormData();
    fd.append("name", name);
    fd.append("category", category);
    fd.append("description", description);
    if (folderPath) fd.append("folder_path", folderPath);
    for (const f of files) fd.append("files", f, f.name || "image.jpg");
    captured.forEach((blob, i) => fd.append("files", blob, `capture-${i + 1}.jpg`));
    const res = await fetch("/api/ar/objects", { method: "POST", body: fd });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.ok === false) throw new Error(data.detail || data.message || ("HTTP " + res.status));
    toast(data.message || `Taught ${name}.`, "ok");
    if (nameEl) nameEl.value = "";
    if (descEl) descEl.value = "";
    if (filesEl) filesEl.value = "";
    _teachCaptured = [];
    _renderTeachCaptured();
    await loadTaughtObjects();
  } catch (err) {
    toast(err.message || "Teaching failed", "bad");
    if (status) status.textContent = `Teach failed: ${err.message || err}`;
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "Teach object"; }
  }
}

async function openSettings() {
  try {
    const st = await api("/api/state");
    const s = st.settings || {};
    $("#set-name").value = s.user_name || "";
    $("#set-gender").value = s.user_gender || "prefer_not_to_say";
    $("#set-lang").value = s.user_language || "auto";
    const pin = $("#set-pin"); if (pin) pin.value = "";
    const vt = $("#voice-thresh"); if (vt) vt.value = Number(s.voice_threshold || 2.5);
    const vtl = $("#voice-thresh-label"); if (vtl) vtl.textContent = Number(s.voice_threshold || 2.5).toFixed(2);
    const ft = $("#face-thresh"); if (ft) ft.value = Number(s.face_threshold || 0.363);
    const ftl = $("#face-thresh-label"); if (ftl) ftl.textContent = Number(s.face_threshold || 0.363).toFixed(3);
    const fr = $("#set-face-required"); if (fr) fr.checked = !!s.face_required;
    const al = $("#set-app-lock"); if (al) al.checked = !!s.app_lock;
    const nt = $("#set-neural-tts"); if (nt) nt.checked = !!S.neuralTts;
    const mEn = $("#set-monitor-enabled"); if (mEn) mEn.checked = s.monitor_enabled !== false;
    const mInt = $("#set-monitor-interval"); if (mInt) mInt.value = Number(s.monitor_interval_sec ?? 300);
    const mLook = $("#set-monitor-lookahead"); if (mLook) mLook.value = Number(s.monitor_calendar_lookahead_min ?? 60);
    const mQs = $("#set-monitor-quiet-start"); if (mQs) mQs.value = s.monitor_quiet_start ?? "";
    const mQe = $("#set-monitor-quiet-end"); if (mQe) mQe.value = s.monitor_quiet_end ?? "";
    const mAut = $("#set-monitor-autonomy"); if (mAut) mAut.value = String(Number(s.monitor_autonomy_level ?? 1));
    const mProj = $("#set-monitor-projects"); if (mProj) mProj.value = s.monitor_project_paths ?? "";
    const mAct = $("#set-monitor-approved-actions"); if (mAct) mAct.value = s.monitor_approved_actions ?? "";
    const mFetch = $("#set-monitor-git-fetch"); if (mFetch) mFetch.checked = s.monitor_git_fetch !== false;
    const mFetchInt = $("#set-monitor-git-fetch-interval"); if (mFetchInt) mFetchInt.value = Number(s.monitor_git_fetch_interval_sec ?? 900);
    const mGhRepos = $("#set-monitor-github-repos"); if (mGhRepos) mGhRepos.value = s.monitor_github_repos ?? "";
    const mGhTok = $("#set-github-token"); if (mGhTok) mGhTok.value = "";
    const mGhStatus = $("#github-token-status"); if (mGhStatus) mGhStatus.textContent = s.github_token_set ? "A GitHub token is saved locally." : "No GitHub token saved.";
    if (S.mood) setMood(S.mood, { pose: false });
    const fs = $("#face-state");
    if (fs) fs.textContent = st.face_models_ready
      ? (st.face_enrolled ? "Face models ready  /  face enrolled." : "Face models ready  /  not enrolled yet.")
      : "Face models not downloaded yet.";
    renderIdentityList($("#voice-profiles"), st.voices || [], "voice", (v) => `${v.samples || 0} samples`);
    renderIdentityList($("#face-profiles"), st.faces || [], "face", (f) => `${f.templates || 0} face template${f.templates === 1 ? "" : "s"}`);
    const mem = $("#memory-db-info"); if (mem) mem.textContent = `${st.stats?.memories ?? 0} memories  /  ${st.stats?.turns ?? 0} turns  /  local SQLite`;
    $("#settings-modal").classList.remove("hidden");
    refreshCameraOptions(preferredCameraId()).catch(() => {});
    loadTaughtObjects().catch(() => {});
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
    monitor_enabled: !!$("#set-monitor-enabled")?.checked,
    monitor_interval_sec: Number($("#set-monitor-interval")?.value || 300),
    monitor_calendar_lookahead_min: Number($("#set-monitor-lookahead")?.value || 60),
    monitor_quiet_start: $("#set-monitor-quiet-start")?.value.trim() || "",
    monitor_quiet_end: $("#set-monitor-quiet-end")?.value.trim() || "",
    monitor_autonomy_level: Number($("#set-monitor-autonomy")?.value || 1),
    monitor_project_paths: $("#set-monitor-projects")?.value || "",
    monitor_approved_actions: $("#set-monitor-approved-actions")?.value.trim() || "",
    monitor_git_fetch: !!$("#set-monitor-git-fetch")?.checked,
    monitor_git_fetch_interval_sec: Number($("#set-monitor-git-fetch-interval")?.value || 900),
    monitor_github_repos: $("#set-monitor-github-repos")?.value || "",
    github_token: $("#set-github-token")?.value.trim() || "",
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
    stopTeachCamera();
    await Promise.allSettled([loadState(), loadNotifications()]);
    if (pin) S.hasPin = true;
  } catch (err) { toast(err.message, "bad"); }
}

async function setManagerPersona(id) {
  const p = S.personas.find(x => x.id === id);
  try {
    const res = await api(`/api/personas/${id}/manager`, { method: "POST" });
    S.managerId = res.manager_persona_id || id;
    S.personas.forEach(x => { x.is_manager = x.id === S.managerId; });
    renderPersonas();
    openCharacters();
    toast(`${p?.name || "Character"} is now the manager - directs tasks to everyone else.`, "ok");
  } catch (err) { toast(err.message, "bad"); }
}

function openCharacters() {
  const list = $("#characters-list");
  list.innerHTML = "";
  for (const p of S.personas) {
    const row = document.createElement("div");
    const isMgr = p.id === S.managerId || !!p.is_manager;
    const isActive = !!p.is_active;
    row.className = "character-row" + (isMgr ? " is-manager" : "");
    row.innerHTML = `<div class="avatar ${p.avatar_img ? "has-img":""}" style="color:${escapeHtml(p.color || "#22d3ee")};background:${escapeHtml(p.color || "#22d3ee")}18">${p.avatar_img ? avatarImg(avatarFace(p.avatar_img),"avatar-img") : escapeHtml(p.avatar || p.name[0])}</div>
      <div class="info"><b>${escapeHtml(p.name)}${isActive ? " / active" : ""}</b><span>${escapeHtml(p.role || "character")} - ${escapeHtml(p.tagline || "")}</span></div>
      <button class="manager-badge${isMgr ? " selected" : ""}" data-manager title="${isMgr ? "This character is the manager and directs tasks to everyone else." : "Select this character as the manager who directs tasks to everyone else."}">${isMgr ? "★ Manager" : "☆ Set manager"}</button>
      <button class="btn ghost tiny" data-activate>Use</button>
      <button class="btn ghost tiny" data-edit>Edit</button>
      <button class="btn danger tiny" data-delete ${isActive ? "disabled title=\"Switch to another character before deleting this one.\"" : ""}>Delete</button>`;
    row.querySelector("[data-manager]").onclick = () => { if (!isMgr) setManagerPersona(p.id); };
    row.querySelector("[data-activate]").onclick = async () => { await selectPersona(p.id); openCharacters(); };
    row.querySelector("[data-edit]").onclick = () => openPersonaEditor(p);
    row.querySelector("[data-delete]").onclick = () => { if (!isActive) deletePersona(p.id); };
    list.appendChild(row);
  }
  $("#characters-modal").classList.remove("hidden");
}

function setCapturedPhotoRow(url, assetId) {
  const row = $("#p-captured-photo");
  const img = $("#p-captured-thumb");
  if (!row || !img) return;
  if (url) {
    img.src = url;
    row.dataset.assetId = assetId || "";
    row.classList.remove("hidden");
  } else {
    img.removeAttribute("src");
    row.dataset.assetId = "";
    row.classList.add("hidden");
  }
}

async function deleteCapturedPhoto() {
  const row = $("#p-captured-photo");
  const assetId = row?.dataset.assetId || S.photoAssetId || "";
  try {
    if (assetId) await api(`/api/characters/${encodeURIComponent(assetId)}/photo`, { method: "DELETE" });
  } catch (e) {
    toast(e.message, "bad");
    return;
  }
  if (S.photoPreviewUrl) {
    try { URL.revokeObjectURL(S.photoPreviewUrl); } catch { /* ignore */ }
    S.photoPreviewUrl = "";
  }
  S.photoAssetId = "";
  S.photoSpec = null;
  setCapturedPhotoRow("", "");
  const st = $("#p-avatar-status");
  if (st) st.textContent = "Captured photo deleted.";
  toast("Captured photo deleted.", "ok");
}

async function openPersonaEditor(p = null) {
  if (S.photoPreviewUrl) {
    try { URL.revokeObjectURL(S.photoPreviewUrl); } catch { /* ignore */ }
  }
  S.photoPreviewUrl = "";
  S.editing = p?.id || null;
  S.photoAssetId = "";
  S.photoSpec = null;
  S.photoLoadSeq = (S.photoLoadSeq || 0) + 1;
  const loadSeq = S.photoLoadSeq;
  setCapturedPhotoRow("", "");
  S.selectedAvatar = p?.avatar_img || (S.avatars[0]?.url || "/api/characters/pixi/images/avatar.webp");
  $("#persona-modal-title").textContent = p ? `Edit ${p.name}` : "New character";
  const pid = $("#p-id"); if (pid) pid.value = p?.id || "";
  $("#p-name").value = p?.name || "";
  $("#p-avatar").value = p?.avatar || "";
  $("#p-color").value = p?.color || "#7dd3fc";
  const genderSel = $("#p-gender"); if (genderSel) genderSel.value = p?.gender || "";
  $("#p-role").value = p?.role || "";
  $("#p-tagline").value = p?.tagline || "";
  $("#p-skillset").value = p?.skillset || "";
  const monEn = $("#p-monitor-enabled"); if (monEn) monEn.checked = !!(p?.monitor_enabled);
  const monInt = $("#p-monitor-interval"); if (monInt) monInt.value = String(p?.monitor_interval_min || 30);
  const monPrompt = $("#p-monitor-prompt"); if (monPrompt) monPrompt.value = p?.monitor_prompt || "";
  $("#p-prompt").value = p?.system_prompt || "";
  $("#p-language").value = p?.language || "auto";
  const voiceKey = p?.voice_id || (p?.name || "pixi").toLowerCase();
  fillVoiceSelect("p-voice", voiceKey);
  const voiceDef = voiceDefaultsFor(voiceKey);
  const savedTone = normalizeVoiceTone(p?.voice_tone) || voiceDef.tone;
  const savedPitch = personaPitchValue(p);
  setVoiceShaping("p", savedTone, savedPitch !== null ? savedPitch : voiceDef.pitch);
  renderAvatarGallery("p-avatar-gallery", S.selectedAvatar);
  wireAvatarGallery("p-avatar-gallery", (url) => { S.selectedAvatar = url; const st=$("#p-avatar-status"); if(st) st.textContent = "Avatar selected."; });
  const st=$("#p-avatar-status"); if(st) st.textContent = "Pick a game-style avatar, or upload/capture a photo to stylize it into the same 2D style.";
  $("#p-captured-delete").onclick = deleteCapturedPhoto;
  if (p?.id) {
    api(`/api/characters/${encodeURIComponent(p.id)}/manifest`).then((m) => {
      if (loadSeq !== S.photoLoadSeq) return;
      const ch = m.character || {};
      if (genderSel && !genderSel.value) {
        const g = String(ch.gender || ch.spec?.gender || "").toLowerCase();
        if (["male", "female", "neutral"].includes(g)) genderSel.value = g;
      }
      if (ch.photo) {
        S.capturedPhotoUrl = ch.photo + "?t=" + Date.now();
        setCapturedPhotoRow(S.capturedPhotoUrl, p.id);
      }
    }).catch(() => {});
  }
  $("#p-delete").classList.toggle("hidden", !p || !!p.is_active);
  $("#p-delete").onclick = () => deletePersona(p.id);
  $("#persona-modal").classList.remove("hidden");
}

async function stylizeAvatarFile(file) {
  if (!file) return;
  const st = $("#p-avatar-status");
  if (st) st.textContent = "Reading key features from the photo and drawing the pixel-art character...";
  const fd = new FormData();
  fd.append("image", file, file.name || "photo.png");
  fd.append("name", ($("#p-name")?.value || "").trim());
  fd.append("persona_id", S.editing || "");
  fd.append("role", ($("#p-role")?.value || "").trim());
  fd.append("tagline", ($("#p-tagline")?.value || "").trim());
  fd.append("persona", ($("#p-prompt")?.value || "").trim());
  fd.append("looks", ($("#p-looks")?.value || "").trim());
  fd.append("skillset", ($("#p-skillset")?.value || "").trim());
  fd.append("gender", $("#p-gender")?.value || "");
  fd.append("voice_id", $("#p-voice")?.value || "");
  const shaping = getVoiceShaping("p");
  fd.append("voice_tone", shaping.tone);
  fd.append("voice_pitch", String(shaping.pitch));
  fd.append("color", ($("#p-color")?.value || "").trim());
  try {
    const r = await apiForm("/api/characters/photo", fd);
    if (!r.httpOk || r.ok === false) throw new Error(r.detail || r.error || "Character photo creation failed");
    if (r.detail && typeof r.detail === "string") throw new Error(r.detail);
    const avatarUrl = r.avatar_img || r.avatar_face || r.url || "";
    S.selectedAvatar = avatarUrl;
    S.photoAssetId = r.asset_id || "";
    S.photoSpec = r.spec || null;
    const spec = r.spec || {};
    // Fill any empty fields from the features extracted from the photo.
    const fill = (sel, val) => { const el = $(sel); if (el && !el.value.trim() && val) el.value = val; };
    fill("#p-name", spec.name);
    fill("#p-role", spec.role);
    fill("#p-tagline", spec.tagline);
    fill("#p-prompt", spec.persona);
    fill("#p-looks", spec.looks);
    if ($("#p-gender") && !$("#p-gender").value && spec.gender) $("#p-gender").value = spec.gender;
    if ($("#p-color") && spec.color) $("#p-color").value = spec.color;
    if (S.photoPreviewUrl) {
      try { URL.revokeObjectURL(S.photoPreviewUrl); } catch { /* ignore */ }
    }
    try { S.photoPreviewUrl = URL.createObjectURL(file); } catch { S.photoPreviewUrl = ""; }
    setCapturedPhotoRow(S.photoPreviewUrl || avatarUrl, r.asset_id || "");
    renderAvatarGallery("p-avatar-gallery", S.selectedAvatar);
    wireAvatarGallery("p-avatar-gallery", (url) => { S.selectedAvatar = url; if(st) st.textContent = "Avatar selected."; });
    if (st) st.textContent = "Character created from photo: 13 poses + avatar saved.";
    toast("Character created from photo.", "ok");
  } catch (e) {
    if (st) st.textContent = e.message;
    toast(e.message, "bad");
  }
}

async function captureAvatarPhoto() {
  try {
    const stream = await openPreferredCameraStream({ hd: true });
    const video = document.createElement("video");
    video.srcObject = stream; video.muted = true; await video.play();
    await new Promise(r => setTimeout(r, 600));
    // Capture at the camera's native (square-cropped) resolution instead of a
    // tiny 512px canvas, so the reference photo stays clear and detailed.
    const vw = video.videoWidth || 1280;
    const vh = video.videoHeight || 720;
    const side = Math.max(1, Math.min(vw, vh));
    const out = Math.min(2048, Math.max(512, side));
    const c = document.createElement("canvas"); c.width = out; c.height = out;
    const ctx = c.getContext("2d");
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(video, (vw - side) / 2, (vh - side) / 2, side, side, 0, 0, out, out);
    stream.getTracks().forEach(t => t.stop());
    const blob = await new Promise(r => c.toBlob(r, "image/png"));
    await stylizeAvatarFile(new File([blob], "capture.png", {type:"image/png"}));
  } catch (e) { toast("Camera unavailable: " + e.message, "bad"); }
}

async function savePersona() {
  const name = $("#p-name").value.trim();
  if (!name) return toast("Name is required.", "bad");
  const gender = ($("#p-gender")?.value || "").trim();
  if (!gender) {
    toast("Choose the character's gender.", "bad");
    $("#p-gender")?.focus();
    return;
  }
  const monitorEnabled = !!$("#p-monitor-enabled")?.checked;
  const shaping = getVoiceShaping("p");
  const body = {
    name: monitorEnabled ? "System Monitor" : name,
    avatar: ($("#p-avatar").value || (monitorEnabled ? "S" : name[0])).toUpperCase(),
    avatar_img: S.selectedAvatar || "",
    color: $("#p-color").value,
    role: ($("#p-role").value.trim() || (monitorEnabled ? "System monitor" : "")),
    tagline: ($("#p-tagline").value.trim() || (monitorEnabled ? "Watches for critical issues and alerts the manager." : "")),
    skillset: ($("#p-skillset")?.value || "").trim(),
    system_prompt: $("#p-prompt").value.trim(),
    gender,
    language: $("#p-language").value,
    voice_id: $("#p-voice")?.value || "pixi",
    voice_tone: shaping.tone,
    voice_pitch: shaping.pitch,
    monitor_enabled: monitorEnabled,
    monitor_interval_min: Math.max(1, parseInt($("#p-monitor-interval")?.value || "30", 10) || 30),
    monitor_prompt: ($("#p-monitor-prompt")?.value || "").trim(),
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
        skillset: body.skillset || "",
        gender: body.gender,
        voice_id: body.voice_id,
        voice_tone: body.voice_tone,
        voice_pitch: body.voice_pitch,
        color: body.color,
        asset_id: S.photoAssetId || "",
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

async function deletePersona(id = null) {
  const targetId = id || S.editing;
  if (!targetId) return;
  const p = (S.personas || []).find(x => x.id === targetId);
  const name = p?.name || targetId;
  const running = activeTasksFor(targetId).length > 0;
  const msg = running
    ? `Delete ${name}? This will stop their running session/task and remove the character. Their memories stay in the database.`
    : `Delete ${name}? Their memories stay in the database.`;
  if (!confirm(msg)) return;
  try {
    await api(`/api/personas/${encodeURIComponent(targetId)}`, { method: "DELETE" });
    S.tasks = (S.tasks || []).filter(t => String(t.target_id || "") !== String(targetId));
    S.personas = await api("/api/personas");
    S.managerId = S.personas.find(p => p.is_manager)?.id || "pixi";
    if (S.ws) S.ws.roomPage = Math.min(Number(S.ws.roomPage || 0), Math.max(0, wsRoomCount() - 1));
    $("#persona-modal")?.classList.add("hidden");
    renderPersonas();
    renderTaskPanel();
    if (!$("#characters-modal")?.classList.contains("hidden")) openCharacters();
    toast(`Character ${name} deleted.`, "ok");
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
  const risk = String(a.risk || "");
  const needsConfirm = !!a.requires_confirmation;
  const confirmHtml = needsConfirm
    ? `<label class="approval-confirm-l"><span>${escapeHtml(a.confirmation_hint || "Enter your PIN or the confirmation phrase.")}</span>
        <input class="approval-confirm" type="password" autocomplete="off" placeholder="Confirmation / PIN" /></label>`
    : "";
  card.innerHTML = `<h4>Approval needed - ${escapeHtml(a.tool)}${risk ? ` <span class="approval-risk">${escapeHtml(risk)}</span>` : ""}</h4>
    <p class="muted small">${escapeHtml(a.reason || "This action changes something on your PC.")}</p>
    <pre>${escapeHtml(JSON.stringify(a.args || {}, null, 2))}</pre>
    ${confirmHtml}
    <div class="approval-error small"></div>
    <div class="row"><button class="btn danger tiny" data-no>Deny</button><button class="btn primary tiny" data-yes>Approve</button></div>`;
  card.querySelector("[data-yes]").onclick = () => decideApproval(a.id, true, card);
  card.querySelector("[data-no]").onclick = () => decideApproval(a.id, false, card);
  $("#approvals").appendChild(card);
  speak("I need your approval for a system action.");
  logEvent(`approval  /  ${a.tool}`);
}

async function decideApproval(id, approved, card) {
  try {
    const input = card.querySelector(".approval-confirm");
    const confirmation = input ? input.value.trim() : "";
    const errEl = card.querySelector(".approval-error");
    if (errEl) errEl.textContent = "";
    if (approved && card.querySelector(".approval-confirm") && !confirmation) {
      if (errEl) errEl.textContent = "Enter the confirmation phrase or PIN first.";
      return;
    }
    const res = await api(`/api/approvals/${id}`, {
      method: "POST", body: JSON.stringify({ approved, confirmation }),
    });
    if (res && res.ok === false) {
      if (errEl) errEl.textContent = res.error || "Approval could not be resolved.";
      else toast(res.error || "Approval could not be resolved.", "bad");
      if (res.expired) card.remove();
      return;
    }
    card.remove();
  } catch (err) { toast(err.message, "bad"); }
}

function upsertTask(task) {
  if (!task || !task.id) return null;
  S.tasks = S.tasks || [];
  const idx = S.tasks.findIndex(t => t.id === task.id);
  if (idx >= 0) S.tasks[idx] = task;
  else S.tasks.unshift(task);
  if (S.tasks.length > 100) S.tasks.length = 100;
  return task;
}

function handleCharacterTask(data) {
  const event = String(data.event || "");
  const task = upsertTask(data.task);
  if (!task) return;
  const targetPid = task.target_id;
  const targetPersona = (S.personas || []).find(x => x.id === targetPid) || {
    id: targetPid, name: task.target_name || targetPid, avatar: (task.target_name || "?")[0], voice_id: targetPid,
  };
  const targetName = targetPersona.name || task.target_name || targetPid;
  const originName = task.origin_name || "manager";
  renderPersonas();

  if (event === "queued" || event === "started" || event === "progress") {
    try { wsOnTaskEvent(event, task); } catch (e) { console.warn("ws task anim", e); }
    // Always refresh the task panel so the manager's work is visible no matter which
    // character is currently selected.
    renderTaskPanel();
    if (S.personaId === targetPid) {
      // When task progress is visible, hide chat loading dots to avoid duplicate "working" indicators.
      $$(`.message.pending[data-pid="${CSS.escape(targetPid)}"]`).forEach(el => { el.style.display = "none"; });
      const lead = event === "queued" ? "Queued" : "Working";
      setCharacterPose("idle", `${lead}: ${String(task.task || "").slice(0, 70)} - ${task.message || ""}`);
    }
    if (event === "started") {
      logEvent(`${targetName} started task: ${String(task.task || "").slice(0, 70)}`);
      setTicker(`${targetName}  /  working on ${String(task.task || "").slice(0, 40)}...`);
    }
    return;
  }

  if (event === "done") {
    // Only process the final completion once per task.
    S.seenTaskDone = S.seenTaskDone || new Set();
    if (S.seenTaskDone.has(task.id)) {
      renderTaskPanel();
      return;
    }
    S.seenTaskDone.add(task.id);
    const ok = task.status === "done";
    const reply = String(task.reply || (ok ? "Task complete." : "I couldn't finish the task."));
    const time = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    renderTaskPanel();
    try { wsOnTaskDone(task, ok); } catch (e) { console.warn("ws task done anim", e); }
    logEvent(`${targetName} ${ok ? "finished" : "failed"} task: ${String(task.task || "").slice(0, 60)}`);
    // Direct chat tasks: chat endpoint already returns/speaks the reply.
    if (task.source === "chat") {
      if (S.personaId === targetPid) {
        setCharacterPose(ok ? "happy" : "sad", reply.split(/[.!?\n]/)[0].slice(0, 70));
      }
    } else {
      if (S.personaId === targetPid) {
        addMessage("assistant", reply,
          `Task ${ok ? "complete" : "failed"} / assigned by ${originName} / ${time}`,
          targetPersona, "task-done");
        setCharacterPose(ok ? "happy" : "sad", reply.split(/[.!?\n]/)[0].slice(0, 70));
      } else {
        toast(`${targetName}: ${ok ? "task done" : "task failed"} - ${reply.slice(0, 140)}`, ok ? "ok" : "bad");
        addMessage("assistant", reply,
          `Task ${ok ? "complete" : "failed"} / ${originName} asked ${targetName} to: ${String(task.task || "").slice(0, 120)}`,
          targetPersona, "task-notify");
      }
      // The working character is the only one who speaks about this task, in
      // their own voice. Speech is serialized so it waits for whoever is talking.
      speak(reply, targetPersona);
    }
    loadMemory();
    loadNotes();
    loadWorld();
    loadTools();
  }
}

async function handleAutomationAppOpen(data) {
  const requestId = String((data && data.request_id) || "");
  const rawApp = (data && data.app && typeof data.app === "object") ? data.app : {};
  const local = (S.installedApps || []).find((a) => a && (a.id === rawApp.id || (a.appId && a.appId === rawApp.appId)));
  const app = { ...rawApp, ...(local || {}) };
  const report = {
    request_id: requestId, ok: false, embedded: false, fallback: false,
    bounds: null, hwnd: 0, pid: 0, app, error: "",
  };
  try {
    const res = await openAppInWorldPanel(app);
    if (res && res.ok) {
      report.ok = true;
      report.embedded = !!res.embedded;
      report.fallback = !!res.fallback;
      report.bounds = res.bounds || null;
      report.mode = res.mode || (arModeActive() ? "ar" : (document.body.classList.contains("classic") ? "classic" : "new"));
      report.hwnd = Number(res.hwnd || 0);
      report.pid = Number(res.pid || 0);
    } else {
      report.error = (res && res.error) || "Could not open application.";
    }
  } catch (err) {
    report.error = (err && err.message) ? err.message : String(err);
  }
  try {
    await fetch("/api/automation/app-ready", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Pixi-Token": S.token || "" },
      body: JSON.stringify(report),
    });
  } catch (err) {
    console.warn("automation app-ready report failed:", err);
  }
}

function connectWs() {
  if (S.ws && S.ws.readyState <= 1) return;
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  try {
    S.ws = new WebSocket(`${proto}//${location.host}/ws`);
  } catch { return; }
  S.ws.onopen = () => { loadTasks(); };
  S.ws.onmessage = (ev) => {
    let data = {};
    try { data = JSON.parse(ev.data); } catch { return; }
    try { window.ARView?.handleWsEvent?.(data); } catch (err) { console.warn("AR event hook failed:", err); }
    if (data.type === "character.task") {
      handleCharacterTask(data);
    } else if (data.type === "character.chat.message") {
      const p = (S.personas || []).find(x => x.id === data.persona_id) || data.persona || { id: data.persona_id, name: data.persona_id };
      const msg = String(data.reply || "").trim();
      if (msg) {
        const t = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
        const meta = `${p.name || "Character"} / ${data.model || "decepticon"} / ${t}`;
        if (S.personaId !== data.persona_id) toast(`${p.name || "Character"}: ${msg.slice(0, 140)}`, "ok");
        addMessage("assistant", msg, meta, p, "task-notify");
        try { speak(msg, p); } catch (_) {}
      }
    } else if (data.type === "automation.app.open") {
      handleAutomationAppOpen(data);
    } else if (data.type === "automation.app.close") {
      closeWorldApp();
    } else if (data.type === "pixi.window.minimize") {
      try { window.pixiDesktop?.minimize?.(); } catch (_) {}
    } else if (data.type === "pixi.window.maximize") {
      try { window.pixiDesktop?.toggleMaximize?.(); } catch (_) {}
    } else if (data.type === "pixi.mode.switch") {
      try { setMode(String(data.mode || "new")); } catch (_) {}
    } else if (data.type === "automation.preempted") {
      try { toast("Automation stopped for your new input.", "ok"); } catch {}
      try { setTicker(""); } catch {}
    } else if (data.type === "automation.preemption.decision") {
      try { logEvent(`Automation ${data.action || "updated"} after user input`); } catch {}
    } else if (data.type === "memory.updated") {
      try {
        if (!$("#memory-modal").classList.contains("hidden")) {
          loadMemory($("#memory-search")?.value.trim() || "");
        }
      } catch {}
    } else if (data.type === "monitor.alert") {
      const name = data.persona_name || "System Monitor";
      const full = String(data.text || "Critical issue detected.");
      const summary = String(data.summary || "").trim() || (full.replace(/^(CRITICAL|OK)\s*:\s*/i, "").split(/\r?\n/).find(s => s.trim()) || full).trim().slice(0, 220);
      const sig = String(data.signature || "");
      const pid = String(data.persona_id || "");
      toast(name + ": " + summary.slice(0, 160), "bad");
      const msgEl = addMessage("assistant", summary, "System monitor alert / critical", { id: data.manager_id || S.managerId, name, avatar: "S", color: "#f59e0b" }, "task-notify monitor-alert");
      if (msgEl) {
        const body = msgEl.querySelector(".body") || msgEl;
        const actions = document.createElement("div");
        actions.className = "monitor-alert-actions";
        const take = document.createElement("button");
        take.className = "monitor-alert-btn action";
        take.textContent = "Take action now";
        take.onclick = async () => {
          if (pid) { try { await selectPersona(pid, true); } catch {} }
          take.disabled = true;
          take.textContent = "Opened";
          toast(`Opened ${name}`, "ok");
        };
        const ignore = document.createElement("button");
        ignore.className = "monitor-alert-btn ignore";
        ignore.textContent = "Ignore";
        ignore.onclick = async () => {
          if (!sig) { ignore.disabled = true; ignore.textContent = "Ignored"; return; }
          ignore.disabled = true;
          try {
            const r = await fetch("/api/monitor/ignore", { method: "POST", headers: { "Content-Type": "application/json", "X-Pixi-Token": S.token || "local" }, body: JSON.stringify({ persona_id: pid, signature: sig }) });
            const d = await r.json().catch(() => ({}));
            if (!r.ok || d.ok === false) throw new Error(d.detail || d.error || "ignore failed");
            ignore.textContent = "Ignored";
            take.disabled = true;
            msgEl.classList.add("monitor-alert-ignored");
            toast("Alert ignored. Same flag won’t be reported again.", "ok");
          } catch (e) {
            ignore.disabled = false;
            toast("Could not ignore alert: " + (e?.message || e), "bad");
          }
        };
        actions.append(take, ignore);
        body.appendChild(actions);
      }
      try { speak(summary, { name, voice_id: data.persona_id || "pixi" }); } catch {}
    } else if (data.type === "monitor.notification") {
      const n = data.notification || {};
      S._notifSeen = S._notifSeen || new Set();
      if (n.id && !S._notifSeen.has(n.id)) {
        S._notifSeen.add(n.id);
        const urgent = n.priority === "high" || n.priority === "critical";
        if (n.message) toast((urgent ? "Alert: " : "Notice: ") + n.message, urgent ? "bad" : "ok");
      }
      loadNotifications();
    } else if (data.type === "monitor.notification.updated") {
      loadNotifications();
    } else if (data.type === "tool") {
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
/* WhatsApp WebSocket bridge (no screenshots - direct WebSocket) */
/* ------------------------------------------------------------------ */
let wsWhatsApp = null;
let waRetry = null;
let waConnected = false;
let waQr = null;
let waWantQr = false;
let waState = "idle"; // idle|connecting|requesting-qr|qr-ready|connected|syncing|done|error
const waBubbles = new Map();
const WA_CHAT_ICON = '<svg class="wa-chat-icon" viewBox="0 0 24 24" aria-hidden="true" fill="currentColor"><path d="M17.472 14.382c-.297-.149-1.758-.867-2.03-.967-.273-.099-.471-.148-.67.15-.197.297-.767.966-.94 1.164-.173.199-.347.223-.644.075-.297-.15-1.255-.463-2.39-1.475-.883-.788-1.48-1.761-1.653-2.059-.173-.297-.018-.458.13-.606.134-.133.298-.347.446-.52.149-.174.198-.298.298-.497.099-.198.05-.371-.025-.52-.075-.149-.669-1.612-.916-2.207-.242-.579-.487-.5-.669-.51-.173-.008-.371-.01-.57-.01-.198 0-.52.074-.792.372-.272.297-1.04 1.016-1.04 2.479 0 1.462 1.065 2.875 1.213 3.074.149.198 2.096 3.2 5.077 4.487.709.306 1.262.489 1.694.625.712.227 1.36.195 1.871.118.571-.085 1.758-.719 2.006-1.413.248-.694.248-1.289.173-1.413-.074-.124-.272-.198-.57-.347m-5.421 7.403h-.004a9.87 9.87 0 0 1-5.031-1.378l-.361-.214-3.741.982.998-3.648-.235-.374a9.86 9.86 0 0 1-1.51-5.26c.001-5.45 4.436-9.884 9.888-9.884 2.64 0 5.122 1.03 6.988 2.898a9.825 9.825 0 0 1 2.893 6.994c-.003 5.45-4.437 9.884-9.885 9.884m8.413-18.297A11.815 11.815 0 0 0 12.05 0C5.495 0 .16 5.335.157 11.892c0 2.096.547 4.142 1.588 5.945L.057 24l6.305-1.654a11.882 11.882 0 0 0 5.683 1.448h.005c6.554 0 11.89-5.335 11.893-11.893a11.821 11.821 0 0 0-3.48-8.413Z"/></svg>';

function waBubbleKey(data) {
  if (data.message_id) return String(data.message_id);
  return `${data.from || ""}:${data.timestamp || ""}`;
}

function ensureWaBubble(data, defaultText = "") {
  const key = waBubbleKey(data);
  let entry = waBubbles.get(key);
  if (entry && entry.el && entry.el.isConnected) return entry;
  const group = data.group || "PIXI";
  const from = data.author || data.from || "Unknown";
  const waMsg = addMessage("assistant", "", "", { id: "whatsapp", name: "WhatsApp", avatar: "W", color: "#25d366" }, "task-notify");
  const waBubble = waMsg && waMsg.querySelector(".bubble");
  let textEl = null;
  let fromEl = null;
  if (waBubble) {
    const head = document.createElement("div");
    head.className = "wa-chat-head";
    head.innerHTML = WA_CHAT_ICON;
    const title = document.createElement("span");
    title.textContent = `WhatsApp ${group}`;
    head.appendChild(title);
    fromEl = document.createElement("div");
    fromEl.className = "wa-chat-from";
    fromEl.textContent = `From: ${from}`;
    textEl = document.createElement("div");
    textEl.className = "wa-chat-text";
    textEl.textContent = defaultText;
    waBubble.replaceChildren(head, fromEl, textEl);
  }
  entry = { el: waMsg, textEl, fromEl };
  waBubbles.set(key, entry);
  if (waBubbles.size > 120) {
    const first = waBubbles.keys().next().value;
    waBubbles.delete(first);
  }
  return entry;
}

function updateWaBubble(data, text, opts = {}) {
  const entry = ensureWaBubble(data, text);
  if (entry.fromEl) {
    const from = data.author || data.from || "Unknown";
    entry.fromEl.textContent = opts.voice ? `From: ${from} (voice message)` : `From: ${from}`;
  }
  if (entry.textEl) entry.textEl.textContent = text;
  scrollBottom?.();
  return entry;
}

function $wa(id) { return document.getElementById(id); }

function setWaStatus(text, showSpinner) {
  const el = $wa("wa-status-text");
  const spin = $wa("wa-spinner");
  if (el) el.textContent = text;
  if (spin) spin.style.display = showSpinner ? "block" : "none";
}

function showWaSection(section) {
  // section: 'status' | 'qr' | 'done' | 'buttons'
  const qrContainer = $wa("whatsapp-qr-container");
  const qrImg = $wa("whatsapp-qr-img");
  const ph = $wa("whatsapp-qr-placeholder");
  const btnRow = $wa("wa-button-row");
  const done = $wa("wa-done");
  const showQR = section === "qr";
  const showStatus = section === "status";
  const showButtons = section === "buttons" || section === "qr";
  if (qrContainer) qrContainer.style.display = showQR ? "block" : "none";
  if (qrImg) { qrImg.style.display = "none"; qrImg.src = ""; }
  if (ph) ph.style.display = showStatus ? "block" : "none";
  if (btnRow) btnRow.style.display = showButtons ? "flex" : "none";
  if (done) done.style.display = section === "done" ? "block" : "none";
}

function closeWhatsAppModal() {
  waWantQr = false;
  waState = "idle";
  const modal = $wa("whatsapp-modal");
  if (modal) modal.classList.add("hidden");
  showWaSection("status");
  setWaStatus("Initializing…", false);
}

function openWhatsAppModal() {
  const modal = $wa("whatsapp-modal");
  if (modal) modal.classList.remove("hidden");
  waQr = null;
  // If WhatsApp is already linked/ready, skip straight to the done/sync state.
  if (waConnected) {
    waWantQr = false;
    waState = "connected";
    setWaStatus("WhatsApp already connected — syncing contacts & groups…", true);
    showWaSection("status");
    syncWhatsappDirectory().then(() => {
      waState = "done";
      setWaStatus("Connected & synced", false);
      showWaSection("done");
      setTimeout(() => { closeWhatsAppModal(); }, 1500);
    }).catch(() => {
      waState = "done";
      setWaStatus("Connected (sync skipped)", false);
      showWaSection("done");
      setTimeout(() => { closeWhatsAppModal(); }, 1500);
    });
    return;
  }
  waWantQr = true;
  waState = "connecting";
  setWaStatus("Connecting to WhatsApp bridge…", true);
  showWaSection("status");
  $wa("whatsapp-qr-img").style.display = "none";
  $wa("whatsapp-qr-img").src = "";
  $wa("wa-done").style.display = "none";
  connectWsWhatsApp();
}

function connectWsWhatsApp() {
  // If the socket is already open, just (re)request the QR immediately.
  if (wsWhatsApp && wsWhatsApp.readyState === WebSocket.OPEN) {
    if (waWantQr) requestWhatsAppQr();
    return;
  }
  if (wsWhatsApp && wsWhatsApp.readyState <= 1) return;
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const host = location.hostname || "127.0.0.1";
  try {
    wsWhatsApp = new WebSocket(`${proto}//${host}:8766/?role=ui`);
  } catch { return; }
  wsWhatsApp.onopen = () => {
    console.log("[whatsapp] WebSocket connected to bridge");
    clearTimeout(waRetry);
    waState = "requesting-qr";
    setWaStatus("Requesting QR code…", true);
    showWaSection("status");
    // Only request QR if the user opened the modal (waWantQr) or if we
    // are mid-flow. A plain page-load WS open must not auto-request QR.
    if (waWantQr) requestWhatsAppQr();
  };
  wsWhatsApp.onmessage = (ev) => {
    let data = {};
    try { data = JSON.parse(ev.data); } catch { return; }
    if (data.type === "qr") {
      waQr = data.qr;
      waState = "qr-ready";
      setWaStatus("QR code ready — scan with your phone", false);
      showWaSection("qr");
      const img = $wa("whatsapp-qr-img");
      if (img && data.qr) { img.src = data.qr; img.style.display = "block"; }
    } else if (data.type === "status") {
      if (waState !== "qr-ready" && waState !== "done" && !waConnected) {
        const msg = String(data.message || "Initializing WhatsApp Web…");
        setWaStatus(msg, true);
        const ph = $wa("whatsapp-qr-placeholder");
        if (ph && !waQr) { ph.style.display = "block"; ph.textContent = msg; }
      }
    } else if (data.type === "ready") {
      // WhatsApp client is linked and ready
      waConnected = true;
      waWantQr = false;
      waState = "connected";
      setWaStatus("WhatsApp connected — syncing contacts & groups…", true);
      showWaSection("status");
      // Fetch contacts + groups so the directory is ready, then auto-close.
      syncWhatsappDirectory().then(() => {
        waState = "done";
        setWaStatus("Connected & synced", false);
        showWaSection("done");
        // Auto-close after a short moment so the user sees confirmation.
        setTimeout(() => { closeWhatsAppModal(); }, 1500);
      }).catch(() => {
        // Even if sync fails, WhatsApp is connected; close the modal.
        waState = "done";
        setWaStatus("Connected (sync skipped)", false);
        showWaSection("done");
        setTimeout(() => { closeWhatsAppModal(); }, 1500);
      });
    } else if (data.type === "incoming_voice") {
      const stage = String(data.stage || "received");
      const group = data.group || "PIXI";
      let line = data.status || "Voice message received";
      if (stage === "verified" && data.transcript) {
        line = `Voice message (${data.speaker || "verified"}): ${data.transcript}`;
      }
      updateWaBubble(data, line, { voice: true });
      if (stage === "received") {
        toast(`WhatsApp ${group}: voice message received`, "ok");
      } else if (stage === "verified") {
        toast(`WhatsApp ${group}: voice verified — ${String(data.transcript || "").slice(0, 80)}`, "ok");
      } else if (stage === "denied") {
        toast(`WhatsApp ${group}: voice ignored (speaker not recognised)`, "bad");
      } else if (stage === "error") {
        toast(`WhatsApp ${group}: voice message failed`, "bad");
      }
      console.log("[whatsapp] Voice:", stage, data.status || data.transcript || data.error || "");
    } else if (data.type === "incoming_message") {
      const from = data.author || data.from || "Unknown";
      const text = data.text || "";
      const group = data.group || "PIXI";
      console.log("[whatsapp] Incoming:", from, text);
      if (data.voice) {
        updateWaBubble(data, `Voice message: ${text}`, { voice: true });
      } else {
        toast(`WhatsApp ${group}: ${text.slice(0, 100)}`, "ok");
        const entry = updateWaBubble(data, text, { voice: false });
        if (entry.fromEl && data.author) entry.fromEl.textContent = `From: ${from}`;
      }
    }
  };
  wsWhatsApp.onclose = () => {
    wsWhatsApp = null;
    waConnected = false;
    clearTimeout(waRetry);
    if (waState !== "done") {
      setWaStatus("Bridge disconnected — retrying…", false);
      showWaSection("buttons");
    }
    waRetry = setTimeout(connectWsWhatsApp, 4000);
  };
  wsWhatsApp.onerror = () => {};
}

async function syncWhatsappDirectory() {
  // Ask the bridge for contacts + groups so PIXI's directory is warm.
  if (!wsWhatsApp || wsWhatsApp.readyState !== WebSocket.OPEN) return;
  return new Promise((resolve) => {
    const rid = Math.random().toString(36).slice(2);
    const timeout = setTimeout(() => { resolve(); }, 8000);
    const handler = (ev) => {
      try {
        const d = JSON.parse(ev.data);
        if (d.type === "contacts_result" && d.request_id === rid) {
          clearTimeout(timeout);
          wsWhatsApp.removeEventListener("message", handler);
          resolve();
        }
      } catch {}
    };
    wsWhatsApp.addEventListener("message", handler);
    wsWhatsApp.send(JSON.stringify({ type: "get_contacts", request_id: rid }));
  });
}

function sendWhatsAppMessage(to, text) {
  if (!wsWhatsApp || wsWhatsApp.readyState !== WebSocket.OPEN) {
    toast("WhatsApp bridge not connected", "bad");
    return;
  }
  wsWhatsApp.send(JSON.stringify({ type: "send_message", to, text }));
}

function requestWhatsAppQr() {
  waWantQr = true;
  const ph = $wa("whatsapp-qr-placeholder");
  if (!wsWhatsApp || wsWhatsApp.readyState > 1) connectWsWhatsApp();
  if (wsWhatsApp && wsWhatsApp.readyState === WebSocket.OPEN) {
    try { wsWhatsApp.send(JSON.stringify({ type: "get_qr" })); } catch {}
    if (ph && !waQr) {
      ph.style.display = "block";
      ph.textContent = "Requesting QR code… (initializing WhatsApp Web)";
      setTimeout(() => {
        if (!waQr && !waConnected && ph && ph.style.display !== "none" && waState !== "qr-ready") {
          ph.textContent = "Still waiting for QR code — click Refresh QR to retry.";
        }
      }, 35000);
    }
  } else if (ph && !waQr) {
    ph.style.display = "block";
    ph.textContent = "Waiting for WhatsApp bridge…";
  }
}

function stopClock() {
  clearInterval(S.clockTimer);
}

function stopClock() {
  clearInterval(S.clockTimer);
}

/* ------------------------------------------------------------------ */
/* clock + awareness */
/* ------------------------------------------------------------------ */
function tickClock() {
  const d = new Date();
  const el = $("#clock-text");
  if (el) el.textContent = fmtClock();
}
function fmtClock() {
  const d = new Date();
  const h = d.getHours();
  const m = String(d.getMinutes()).padStart(2, "0");
  return `${h}:${m}`;
}
async function resolveWeatherCoords() {
  try {
    const pos = await new Promise((res, rej) =>
      navigator.geolocation.getCurrentPosition(res, rej, { timeout: 6000, maximumAge: 600000 })
    );
    return { lat: pos.coords.latitude, lon: pos.coords.longitude };
  } catch {
    /* permission denied or unavailable */
  }
  // Electron main resolves a coarse location without renderer restrictions.
  try {
    const desktop = window.pixiDesktop;
    if (desktop && typeof desktop.getLocation === "function") {
      const loc = await desktop.getLocation();
      if (loc && loc.ok && loc.latitude != null && loc.longitude != null) {
        return { lat: Number(loc.latitude), lon: Number(loc.longitude) };
      }
    }
  } catch {
    /* try direct lookups below */
  }
  for (const url of ["https://ipapi.co/json/", "https://ipwho.is/", "http://ip-api.com/json/"]) {
    try {
      const res = await fetch(url, { signal: AbortSignal.timeout(6000) });
      const j = await res.json();
      const lat = j.latitude ?? j.lat;
      const lon = j.longitude ?? j.lon;
      if (lat != null && lon != null) return { lat: Number(lat), lon: Number(lon) };
    } catch {
      /* next provider */
    }
  }
  return null;
}
function renderWeatherText() {
  const el = $("#weather-text");
  if (!el) return;
  if (S.weatherTemp != null) el.textContent = S.weatherTemp + "°C";
  else el.textContent = "--°";
}
async function fetchWeather() {
  try {
    const coords = await resolveWeatherCoords();
    if (!coords) throw new Error("no location");
    const { lat, lon } = coords;
    const r = await fetch(`https://api.open-meteo.com/v1/forecast?latitude=${lat}&longitude=${lon}&current_weather=true&timezone=auto`, { signal: AbortSignal.timeout(8000) });
    const j = await r.json();
    const t = j.current_weather && j.current_weather.temperature;
    if (t != null) {
      S.weatherTemp = Math.round(t);
      const code = j.current_weather.weathercode ?? j.current_weather.weather_code;
      S.weatherCode = code != null ? Number(code) : null;
      try {
        localStorage.setItem("pixi_weather", JSON.stringify({ temp: S.weatherTemp, code: S.weatherCode, ts: Date.now() }));
      } catch { /* storage unavailable */ }
      renderWeatherText();
    }
    return S.weatherTemp;
  } catch (e) {
    // Keep a cached temperature visible instead of blanking the widget when a
    // transient network request fails.
    if (S.weatherTemp == null) renderWeatherText();
    return S.weatherTemp;
  }
}
function startClock() {
  tickClock();
  S.weatherPromise = fetchWeather();
  clearInterval(S.clockTimer);
  S.clockTimer = setInterval(() => { tickClock(); S.weatherPromise = fetchWeather(); }, 60000);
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

function obHint(text) {
  const el = $("#ob-hint");
  if (el) el.textContent = text || "";
}

function obCurrentProfile() {
  const key = S.obPersonaKey;
  const base = (key && OB_PRESETS[key]) || OB_PRESETS.pixi;
  const shaping = getVoiceShaping("ob");
  return {
    ...base,
    id: base.voice_id || "pixi",
    name: ($("#ob-persona-name")?.value || base.name || "Pixi").trim() || "Pixi",
    role: ($("#ob-role")?.value || base.role || "").trim(),
    tagline: ($("#ob-tagline")?.value || base.tagline || "").trim(),
    color: $("#ob-color")?.value || base.color || "#22d3ee",
    voice_id: $("#ob-voice")?.value || base.voice_id || "pixi",
    voice_tone: shaping.tone,
    voice_pitch: shaping.pitch,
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
  const voiceKey = p.voice_id || p.name?.toLowerCase() || "pixi";
  const voiceDef = voiceDefaultsFor(voiceKey);
  setVoiceShaping("ob", voiceDef.tone, voiceDef.pitch);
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
  const obVoiceKey = active.voice_id || OB_PRESETS[S.obPersonaKey || "pixi"].voice_id || "pixi";
  fillVoiceSelect("ob-voice", obVoiceKey);
  const obVoiceDef = voiceDefaultsFor(obVoiceKey);
  const obSavedPitch = personaPitchValue(active);
  setVoiceShaping(
    "ob",
    normalizeVoiceTone(active.voice_tone) || obVoiceDef.tone,
    obSavedPitch !== null ? obSavedPitch : obVoiceDef.pitch,
  );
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
  const shaping = getVoiceShaping("ob");
  const toneLabel = VOICE_TONES.find(t => t.id === shaping.tone)?.label || "Natural";
  const pitchLabel = `${shaping.pitch > 0 ? "+" : ""}${shaping.pitch} Hz`;
  const rows = [
    ["You", $("#ob-name").value.trim() || "-"],
    ["Pronouns", genderLabels[g] || genderLabels.prefer_not_to_say],
    ["Companion", $("#ob-persona-name").value.trim() || "Pixi"],
    ["Voice tone", `${toneLabel} / ${pitchLabel}`],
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
  const opened = await applyCameraSelection(
    obCam, $("#ob-camera"), $("#ob-camera-select"), preferredCameraId(), { quiet: true },
  );
  if (!opened) {
    $("#ob-face-hint").textContent = "Camera unavailable or permission denied - you can skip.";
  }
}

function obStopCamera() {
  if (obCam.stream) obCam.stream.getTracks().forEach(t => t.stop());
  obCam.stream = null;
  obCam.activeId = "";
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
    persona_voice_tone: getVoiceShaping("ob").tone,
    persona_voice_pitch: getVoiceShaping("ob").pitch,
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

function setMode(mode) {
  if (typeof mode === "boolean") mode = mode ? "classic" : "new";
  if (mode !== "new" && mode !== "classic" && mode !== "ar") mode = "new";
  const classic = mode === "classic";
  const arMode = mode === "ar";
  document.body.classList.toggle("classic", classic);
  document.body.classList.toggle("ar-mode", arMode);
  $("#mode-toggle").textContent = classic ? "Character Workspace" : "New mode";
  $("#mode-toggle").title = classic ? "Back to the new bridge" : "Open the Character Workspace office";
  const segNew = $("#seg-new"), segClassic = $("#seg-classic"), segAr = $("#seg-ar");
  if (segNew) segNew.classList.toggle("active", mode === "new");
  if (segClassic) segClassic.classList.toggle("active", classic);
  if (segAr) segAr.classList.toggle("active", arMode);
  const hint = $("#stage-hint");
  if (hint) hint.textContent = arMode
    ? "AR view active"
    : classic
      ? "Click any character in the office to chat with them"
      : 'Hold the orb or the mic " or double-press Space " to speak';
  if (classic) { renderWorkspace(); wsStartWalkTick(); }
  try { window.ARView?.onModeChange?.(mode); } catch (err) { console.warn("AR mode sync failed:", err); }
  if (arMode) {
    try { fetch('/api/ar/ping', { method: 'POST' }).catch(() => {}); } catch (_) {}
  } else {
    try { fetch('/api/ar/deactivate', { method: 'POST' }).catch(() => {}); } catch (_) {}
  }
  mountWorldAppHostForMode();
  if (WORLD_APP.app) scheduleWorldAppLayout();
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
  initVoiceShaping("p");
  initVoiceShaping("ob");
  [["ob", "#ob-voice"], ["p", "#p-voice"]].forEach(([prefix, sel]) => {
    $(sel)?.addEventListener("change", (e) => {
      const def = voiceDefaultsFor(e.target.value);
      setVoiceShaping(prefix, def.tone, def.pitch);
      const shaping = getVoiceShaping(prefix);
      playVoiceDemo(e.target.value, { voice_tone: shaping.tone, voice_pitch: shaping.pitch });
    });
  });
  window.speechSynthesis?.addEventListener?.("voiceschanged", refreshVoiceSelects);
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
  $("#unlock-face").onclick = () => openCamera("unlock");
  $("#unlock-pin-go").onclick = unlockPin;
  $("#unlock-pin-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); unlockPin(); }
  });

  /* chat */
  $("#send").onclick = () => { bargeInSpeech(); sendText($("#text").value); };
  $("#text").addEventListener("input", () => { bargeInSpeech(); autosize(); });
  $("#text").addEventListener("keydown", (e) => {
    // First keystroke interrupts speech immediately (not only on Enter/send).
    if (!e.ctrlKey && !e.metaKey && !e.altKey) bargeInSpeech();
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
  const pPrev = $("#persona-prev");
  const pNext = $("#persona-next");
  if (pPrev) pPrev.onclick = () => { const l = $("#persona-strip-list"); if (l) l.scrollBy({left:-152, behavior:"smooth"}); setTimeout(syncPersonaStripNav, 250); };
  if (pNext) pNext.onclick = () => { const l = $("#persona-strip-list"); if (l) l.scrollBy({left:152, behavior:"smooth"}); setTimeout(syncPersonaStripNav, 250); };
  const pList = $("#persona-strip-list");
  if (pList) pList.addEventListener("scroll", () => syncPersonaStripNav(), {passive:true});
  window.addEventListener("resize", () => syncPersonaStripNav());
  $("#character-new").onclick = () => openPersonaEditor();
  $("#mode-toggle").onclick = () => setMode(!document.body.classList.contains("classic"));
  $("#seg-new").onclick = () => setMode("new");
  $("#seg-classic").onclick = () => setMode("classic");
  const segArBtn = $("#seg-ar");
  if (segArBtn) segArBtn.onclick = () => setMode("ar");
  /* floating toggle removed: default floating layout */
  $("#awareness-toggle").onclick = toggleAwareness;

  /* character workspace: click any character in the office to chat */
  const wsHost = $("#workspace-scene");
  if (wsHost) {
    wsHost.addEventListener("click", (e) => {
      const el = e.target.closest("[data-char]");
      if (!el) return;
      const pid = el.dataset.char;
      if (pid && pid !== S.personaId) selectPersona(pid);
    });
  }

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
  $("#hub-prev").onclick = () => { if ((S.visualIndex || 0) > 0) showVisualIndex(S.visualIndex - 1); };
  $("#hub-next").onclick = () => { if (S.visualIndex < (S.visualItems?.length || 0) - 1) showVisualIndex(S.visualIndex + 1); };
  refreshVisualGallery().catch(() => {});

  /* world */
  $("#world-refresh").onclick = () => Promise.allSettled([loadWorld(), loadNotifications()]);
  const runNow = () => runMonitorNow();
  if ($("#proactive-check")) $("#proactive-check").onclick = runNow;
  if ($("#monitor-run-now")) $("#monitor-run-now").onclick = runNow;
  if ($("#monitor-open-world")) $("#monitor-open-world").onclick = () => {
    $("#settings-modal").classList.add("hidden");
    document.querySelector(".world-panel")?.scrollIntoView({ behavior: "smooth", block: "start" });
    loadNotifications();
  };

  /* memory */
  let timer;
  const reloadMemoryFiltered = () => loadMemory($("#memory-search").value.trim());
  $("#memory-search").addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(reloadMemoryFiltered, 350);
  });
  $("#memory-category-filter")?.addEventListener("change", reloadMemoryFiltered);
  $("#memory-show-archived")?.addEventListener("change", reloadMemoryFiltered);
  $("#memory-show-superseded")?.addEventListener("change", reloadMemoryFiltered);
  $("#memory-reindex")?.addEventListener("click", async () => {
    try {
      const res = await api("/api/memory/embeddings/reindex", { method: "POST", body: JSON.stringify({}) });
      if (res.ok) toast(`Indexed ${res.embedded || 0} memories (${res.remaining || 0} remaining).`, "ok");
      else toast(res.error || "Embeddings unavailable.", "bad");
      await reloadMemoryFiltered();
    } catch (err) { toast(err.message, "bad"); }
  });
  $("#memory-add").onclick = () => addMemory("fact");
  $("#note-add").onclick = () => addMemory("note");
  $("#memory-chunk").onclick = compressMemory;
  $("#memory-chunk-2").onclick = compressMemory;
  $("#memory-calendar-sync")?.addEventListener("click", syncMemoryCalendar);
  $("#memory-reflect")?.addEventListener("click", reflectMemory);
  $("#memory-refresh").onclick = () => loadMemory();

  /* settings */
  $("#settings-modal").addEventListener("click", (e) => { if (e.target.id === "settings-modal") { $("#settings-modal").classList.add("hidden"); stopTeachCamera(); } });
  const saveBtn = document.createElement("button");
  saveBtn.className = "btn primary";
  saveBtn.textContent = "Save settings";
  saveBtn.onclick = saveSettings;
  $("#settings-modal .modal-body").appendChild(saveBtn);
  const teachBtn = $("#teach-object-save");
  if (teachBtn) teachBtn.onclick = () => { teachObjectFromSettings().catch((err) => toast(err.message || "Teach failed", "bad")); };
  const teachRefresh = $("#teach-object-refresh");
  if (teachRefresh) teachRefresh.onclick = () => { loadTaughtObjects().catch((err) => toast(err.message || "Refresh failed", "bad")); };
  const teachCamStart = $("#teach-camera-start");
  if (teachCamStart) teachCamStart.onclick = () => { startTeachCamera().catch((err) => toast(err.message || "Camera failed", "bad")); };
  const teachCamShot = $("#teach-camera-shot");
  if (teachCamShot) teachCamShot.onclick = () => { captureTeachPhoto(); };
  const teachCamStop = $("#teach-camera-stop");
  if (teachCamStop) teachCamStop.onclick = () => { stopTeachCamera(); };
  const teachCapClear = $("#teach-capture-clear");
  if (teachCapClear) teachCapClear.onclick = () => { _teachCaptured = []; _renderTeachCaptured(); };
  const teachDelSel = $("#teach-object-delete-selected");
  if (teachDelSel) teachDelSel.onclick = () => { deleteSelectedTaughtObject().catch((err) => toast(err.message || "Delete failed", "bad")); };
  const teachCamSel = $("#teach-camera-select");
  if (teachCamSel) teachCamSel.onchange = () => {
    const wanted = teachCamSel.value || "";
    savePreferredCameraId(wanted);
    if (_teachCameraStream) startTeachCamera().catch((err) => toast(err.message || "Camera switch failed", "bad"));
    else refreshCameraOptions(wanted).catch(() => {});
  };
  const faceCamSel = $("#face-camera-select");
  if (faceCamSel) faceCamSel.onchange = () => {
    const wanted = faceCamSel.value || "";
    savePreferredCameraId(wanted);
    refreshCameraOptions(wanted).catch(() => {});
  };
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
  { id:'people', title:'Enable People API (Google Contacts)', url:'https://console.cloud.google.com/apis/library/people.googleapis.com', lines:[
    'Make sure the PIXI Assistant project is selected at the top.',
    'Click ENABLE (or skip if it already says API enabled).',
    'This lets PIXI read your Google Contacts names, phone numbers and email addresses.'
  ], fields:[] },
  { id:'consent', title:'Configure OAuth consent screen', url:'https://console.cloud.google.com/apis/credentials/consent', lines:[
    'For a normal personal Gmail account: choose External (Internal is only for Google Workspace organizations).',
    'Fill App name, User support email, Developer contact email. Save/continue.',
    'Scopes: make sure https://www.googleapis.com/auth/contacts.readonly is included (add it if prompted, together with calendar and Gmail scopes).',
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

// Paperclip attachment button + drag-and-drop + clipboard image paste
const attachBtn = $("#attach-btn");
const attachInput = $("#attach-input");
if (attachBtn && attachInput) {
  attachBtn.onclick = () => attachInput.click();
  attachInput.onchange = async () => {
    if (attachInput.files && attachInput.files.length) {
      await uploadChatFiles(attachInput.files);
      attachInput.value = "";
    }
  };
}
const textComposer = $("#text");
if (textComposer) {
  textComposer.addEventListener("paste", async (ev) => {
    const items = Array.from(ev.clipboardData?.items || []);
    const files = items.filter((it) => it.kind === "file").map((it) => it.getAsFile()).filter(Boolean);
    if (files.length) {
      ev.preventDefault();
      await uploadChatFiles(files);
    }
  });
}
const composerEl = document.querySelector(".composer");
if (composerEl) {
  composerEl.addEventListener("dragover", (ev) => { ev.preventDefault(); });
  composerEl.addEventListener("drop", async (ev) => {
    ev.preventDefault();
    if (ev.dataTransfer?.files?.length) await uploadChatFiles(ev.dataTransfer.files);
  });
}

// ---------------------------------------------------------------------------
// Colab GPU Server ($0 Self-Hosted VLM + Full-Duplex PersonaPlex) Settings UI
// ---------------------------------------------------------------------------
async function refreshColabStatus(force = false) {
  const stEl = $("#colab-status");
  if (!stEl) return;
  try {
    const r = await api(`/api/colab/status${force ? "?force=1" : ""}`);
    const nb = $("#set-colab-notebook-url");
    const gw = $("#set-colab-gateway-url");
    const ar = $("#set-colab-auto-restart");
    if (nb && !nb.value && r.notebook_url) nb.value = r.notebook_url;
    if (gw && !gw.value && r.gateway_url) gw.value = r.gateway_url;
    if (ar && typeof r.auto_restart === "boolean") ar.checked = r.auto_restart;
    if (r.healthy) {
      const parts = [];
      parts.push(r.vllm_ready ? `VLM Ready (${r.vllm_model || "vLLM"})` : "VLM starting…");
      parts.push(r.personaplex_ready ? "PersonaPlex Live" : "Voice standby");
      if (r.gpu) parts.push(`${r.gpu} ${r.vram_gb || ""}GB`);
      stEl.textContent = "Connected — " + parts.join(" · ");
      stEl.style.color = "#4ade80";
    } else if (r.configured) {
      stEl.textContent = `Configured but offline (${r.error || "idle"}) — click Wake Colab Now or restart Colab.`;
      stEl.style.color = "#fbbf24";
    } else {
      stEl.textContent = "Not configured — using fallback cloud chain. Open the setup guide below for $0 self-hosted VLM + Voice.";
      stEl.style.color = "";
    }
  } catch {
    stEl.textContent = "Could not check Colab gateway status.";
  }
}

const colabSaveBtn = $("#colab-save-test");
if (colabSaveBtn) {
  colabSaveBtn.onclick = async () => {
    const nb = ($("#set-colab-notebook-url")?.value || "").trim();
    const gw = ($("#set-colab-gateway-url")?.value || "").trim();
    const ar = !!($("#set-colab-auto-restart")?.checked);
    colabSaveBtn.disabled = true;
    try {
      const r = await api("/api/colab/config", {
        method: "POST",
        body: JSON.stringify({ notebook_url: nb, gateway_url: gw, auto_restart: ar }),
      });
      await refreshColabStatus(true);
      toast(r.healthy ? "Colab GPU gateway connected ($0 VLM primary)!" : "Saved Colab config (gateway currently offline).", r.healthy ? "ok" : "warn");
    } catch (err) {
      toast("Failed to save Colab config: " + (err.message || err), "bad");
    } finally {
      colabSaveBtn.disabled = false;
    }
  };
}

const colabWakeBtn = $("#colab-wake-now");
if (colabWakeBtn) {
  colabWakeBtn.onclick = async () => {
    try {
      const r = await api("/api/colab/restart", { method: "POST" });
      toast(r.ok ? (r.message || "Opening Colab notebook…") : (r.error || "Could not wake Colab."), r.ok ? "ok" : "bad");
    } catch (err) {
      toast("Wake failed: " + (err.message || err), "bad");
    }
  };
}

const colabDuplexBtn = $("#colab-duplex-toggle");
if (colabDuplexBtn) {
  colabDuplexBtn.onclick = async () => {
    if (!window.PixiDuplex) { toast("Full-duplex module not loaded.", "bad"); return; }
    if (window.PixiDuplex.isActive()) {
      window.PixiDuplex.stop();
      colabDuplexBtn.textContent = "Start Live Full-Duplex Voice";
      toast("Full-duplex PersonaPlex stopped.", "ok");
      return;
    }
    colabDuplexBtn.disabled = true;
    try {
      const pid = (S && S.activePersonaId) || "pixi";
      let liveLine = "";
      const res = await window.PixiDuplex.start(pid, {
        onStatus: (msg, live) => {
          colabDuplexBtn.textContent = live ? "Stop Live Full-Duplex Voice" : "Start Live Full-Duplex Voice";
        },
        onToken: (tok) => {
          liveLine += tok;
          const cap = $("#voice-caption") || $("#status-text");
          if (cap) cap.textContent = liveLine.slice(-160);
        },
      });
      toast(res.ok ? "Live full-duplex PersonaPlex connected!" : ("Full-duplex unavailable: " + res.detail), res.ok ? "ok" : "warn");
    } finally {
      colabDuplexBtn.disabled = false;
    }
  };
}

/* ------------------------- Spotify guided setup ------------------------- */
let SPOTIFY_REDIRECT_URI = "http://127.0.0.1:8765/api/spotify/callback";
let _spSetupPoll = null;

function spotifyGuideSteps() {
  return [
    {
      id: "login",
      title: "Sign in to Spotify for Developers",
      url: "https://developer.spotify.com/dashboard",
      lines: [
        "Sign in with the Spotify account you use for playlists (Premium is required to start and control playback through the API).",
        "If this is your first visit, accept the Spotify Developer Terms.",
        "You should land on your Dashboard.",
      ],
      fields: [],
    },
    {
      id: "create",
      title: "Create a new Spotify app",
      url: "https://developer.spotify.com/dashboard/create",
      lines: [
        "App name: PIXI Player (any name works).",
        "App description: Personal media player for PIXI.",
        "Redirect URI: paste the address below exactly, then click Add.",
        "Under \"Which API/SDKs are you planning to use?\" tick Web API.",
        "Accept the terms and click Save.",
      ],
      fields: [["App name", "PIXI Player"], ["Redirect URI", SPOTIFY_REDIRECT_URI], ["API/SDK", "Web API"]],
    },
    {
      id: "redirect",
      title: "Confirm the Redirect URI",
      url: "https://developer.spotify.com/dashboard",
      lines: [
        "Open your PIXI app from the Dashboard.",
        "Click Settings (or Edit Settings) and find Redirect URIs.",
        "Make sure the address below is listed exactly. Add it and click Save if it's missing.",
      ],
      fields: [["Redirect URI", SPOTIFY_REDIRECT_URI]],
    },
    {
      id: "creds",
      title: "Copy Client ID & Client Secret",
      url: "https://developer.spotify.com/dashboard",
      lines: [
        "Open your app and stay on Basic Information.",
        "Copy the Client ID.",
        "Click View client secret, then copy the Client Secret.",
        "Keep both handy for the last step.",
      ],
      fields: [],
    },
    {
      id: "connect",
      title: "Save credentials & connect",
      url: "https://developer.spotify.com/dashboard",
      lines: [
        "Paste the Client ID and Client Secret in the boxes below.",
        "Click Save credentials, then Connect Spotify.",
        "Approve access in the opened Spotify tab. PIXI connects automatically when you return.",
        "Keep the Spotify desktop app open on this PC so playlists can start playing here.",
      ],
      fields: [["Redirect URI", SPOTIFY_REDIRECT_URI]],
    },
  ];
}

let _spsetupIndex = 0;
const _spsetupDone = new Set();

function renderSpotifySetup() {
  const steps = spotifyGuideSteps();
  if (_spsetupIndex >= steps.length) _spsetupIndex = steps.length - 1;
  const step = steps[_spsetupIndex];
  const box = $("#spsetup-steps");
  if (!box) return;
  box.innerHTML = `
    <div class="gsetup-step">
      <div class="row" style="justify-content:space-between;align-items:center;margin-bottom:8px">
        <h3 style="margin:0">${_spsetupIndex + 1}. ${escapeHtml(step.title)}</h3>
        <button class="btn" id="spsetup-open-tab">Open this tab</button>
      </div>
      <ul style="margin:0 0 10px 18px">${step.lines.map(l => `<li>${escapeHtml(l)}</li>`).join("")}</ul>
      ${step.fields.length ? `<div class="gsetup-fields">${step.fields.map(([k, v]) => `<div class="row" style="justify-content:space-between;gap:12px;padding:6px 0;border-bottom:1px solid var(--line,#333)"><span class="muted small">${escapeHtml(k)}</span><code style="user-select:all">${escapeHtml(v)}</code></div>`).join("")}</div>` : ""}
      <p class="muted small" style="margin-top:10px">After you complete this in Spotify, click <b>Mark step done</b>.</p>
    </div>`;
  $("#spsetup-counter").textContent = `Step ${_spsetupIndex + 1} / ${steps.length}`;
  $("#spsetup-prev").disabled = _spsetupIndex === 0;
  $("#spsetup-next").textContent = _spsetupIndex === steps.length - 1 ? "Finish setup" : "Mark step done";
  $("#spsetup-final").classList.toggle("hidden", _spsetupIndex !== steps.length - 1);
  $("#spsetup-open-tab").onclick = () => window.open(step.url, "_blank");
}

function openSpotifySetupModal() {
  _spsetupIndex = 0;
  renderSpotifySetup();
  $("#spotify-setup-modal").classList.remove("hidden");
}

function startSpotifySetupPolling() {
  if (_spSetupPoll) clearInterval(_spSetupPoll);
  let n = 0;
  _spSetupPoll = setInterval(async () => {
    n += 1;
    const modal = $("#spotify-setup-modal");
    if (!modal || modal.classList.contains("hidden") || n > 60) {
      clearInterval(_spSetupPoll);
      _spSetupPoll = null;
      return;
    }
    try {
      const s = await api("/api/spotify/status");
      if (s.connected) {
        clearInterval(_spSetupPoll);
        _spSetupPoll = null;
        const st = $("#spsetup-final-status");
        if (st) st.textContent = `Connected${s.user ? " as " + s.user : ""}. Your playlists are loading beside the orb.`;
        toast("Spotify connected.", "ok");
        await refreshSpotifyStatus();
        modal.classList.add("hidden");
      }
    } catch { /* keep polling quietly */ }
  }, 2500);
}

$("#spsetup-prev").onclick = () => { if (_spsetupIndex > 0) { _spsetupIndex -= 1; renderSpotifySetup(); } };
$("#spsetup-next").onclick = () => {
  const steps = spotifyGuideSteps();
  _spsetupDone.add(steps[_spsetupIndex].id);
  if (_spsetupIndex < steps.length - 1) {
    _spsetupIndex += 1;
    renderSpotifySetup();
  } else {
    $("#spsetup-final").classList.remove("hidden");
    toast("Setup steps completed. Save credentials and connect.", "ok");
  }
};
$("#spsetup-save").onclick = async () => {
  const client_id = $("#spsetup-client-id").value.trim();
  const client_secret = $("#spsetup-client-secret").value.trim();
  if (!client_id || !client_secret) return toast("Paste Client ID and Client Secret first.", "bad");
  try {
    await api("/api/spotify/config", { method: "POST", body: JSON.stringify({ client_id, client_secret }) });
    const sid = $("#set-spotify-client-id");
    const ssec = $("#set-spotify-client-secret");
    if (sid) { sid.value = ""; sid.placeholder = "Client ID saved (leave blank to keep)"; }
    if (ssec) ssec.value = "";
    $("#spsetup-final-status").textContent = "Credentials saved locally.";
    toast("Spotify credentials saved.", "ok");
    await refreshSpotifyStatus().catch(() => {});
  } catch (e) { toast(e.message, "bad"); }
};
$("#spsetup-connect").onclick = async () => {
  const client_id = $("#spsetup-client-id").value.trim();
  const client_secret = $("#spsetup-client-secret").value.trim();
  try {
    if (client_id || client_secret) {
      const cfg = {};
      if (client_id) cfg.client_id = client_id;
      if (client_secret) cfg.client_secret = client_secret;
      await api("/api/spotify/config", { method: "POST", body: JSON.stringify(cfg) });
      const sid = $("#set-spotify-client-id");
      if (sid) { sid.value = ""; sid.placeholder = "Client ID saved (leave blank to keep)"; }
      const ssec = $("#set-spotify-client-secret");
      if (ssec) ssec.value = "";
    }
    const res = await api("/api/spotify/connect");
    if (res.redirect_uri) {
      SPOTIFY_REDIRECT_URI = res.redirect_uri;
      const ru = $("#spotify-redirect-uri");
      if (ru) ru.textContent = res.redirect_uri;
    }
    if (res.url) window.open(res.url, "_blank");
    $("#spsetup-final-status").textContent = "Spotify consent opened. Approve access in the browser — PIXI will connect automatically.";
    startSpotifySetupPolling();
  } catch (e) { toast(e.message, "bad"); }
};
const ssg = $("#spotify-setup-guide");
if (ssg) ssg.onclick = () => openSpotifySetupModal();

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
openSettings = async function() {
  await _openSettingsOrig();
  if (typeof refreshColabStatus === "function") refreshColabStatus(false);
  await refreshGoogleStatus().catch(() => {});
  await refreshSpotifyStatus().catch(() => {});
};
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
      toast(res.ok ? "Voice enrolled." : (res.error || res.detail || "Failed"), res.ok ? "ok" : "bad");
      if (res.ok) {
        await loadState().catch(() => {});
        if (!$("#settings-modal").classList.contains("hidden")) await openSettings();
      }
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
    const typed = ($("#face-new-name")?.value || "").trim();
    let name = typed;
    if (!name) {
      const answer = prompt("Name this face profile", ($("#set-name")?.value || "").trim() || "owner");
      name = (answer || "").trim();
      if (!name) return toast("Enter a name first.", "bad");
      const inp = $("#face-new-name");
      if (inp) inp.value = name;
    }
    await openCamera("enroll", name);
  };
  bindIdentityModal();
  bindMedia();

  /* personae */
  $("#persona-modal").addEventListener("click", (e) => { if (e.target.id === "persona-modal") $("#persona-modal").classList.add("hidden"); });
  $("#p-save").onclick = savePersona;
  $("#p-delete").onclick = deletePersona;
  $$("[data-close]").forEach(b => b.onclick = () => {
    const m = b.closest(".modal");
    if (m && m.id === "camera-modal") closeCamera();
    else if (m && m.id === "settings-modal") { stopTeachCamera(); m.classList.add("hidden"); }
    else if (m) m.classList.add("hidden");
  });

  /* whatsapp */
  const wmc = $("#whatsapp-modal-close");
  if (wmc) wmc.onclick = closeWhatsAppModal;
  const wmClose = $("#whatsapp-close");
  if (wmClose) wmClose.onclick = closeWhatsAppModal;
  const wmRefresh = $("#whatsapp-refresh");
  if (wmRefresh) wmRefresh.onclick = () => { waQr = null; requestWhatsAppQr(); };
  $("#whatsapp-modal").addEventListener("click", (e) => { if (e.target.id === "whatsapp-modal") closeWhatsAppModal(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeWhatsAppModal(); });

  const waBtn = $("#wa-connect-btn");
  if (waBtn) waBtn.onclick = () => { openWhatsAppModal(); };

  /* camera */
  $("#camera-shoot").onclick = captureShot;
  $("#camera-select")?.addEventListener("change", (e) => switchCameraDevice("modal", e.target));
  $("#ob-camera-select")?.addEventListener("change", (e) => switchCameraDevice("ob", e.target));
  navigator.mediaDevices?.addEventListener?.("devicechange", () => {
    if (camera.stream) refreshCameraOptions(camera.activeId || "");
    else if (obCam.stream) refreshCameraOptions(obCam.activeId || "");
  });
  $("#camera-modal").addEventListener("click", (e) => { if (e.target.id === "camera-modal") closeCamera(); });

  bindHubGestures();
  window.addEventListener("beforeunload", () => {
    if (S.ws) S.ws.close();
    if (wsWhatsApp) wsWhatsApp.close();
  });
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

/* ------------------------------------------------------------------ */
/* media player window (SMTC + Spotify)                                */
/* ------------------------------------------------------------------ */
const MEDIA_ICONS = {
  play: '<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>',
  pause: '<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor"><path d="M7 5h4v14H7zM13 5h4v14h-4z"/></svg>',
  prev: '<svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor"><path d="M6 6h2.5v12H6zM9.5 12 18 18V6z"/></svg>',
  next: '<svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor"><path d="M15.5 6H18v12h-2.5zM6 18l8.5-6L6 6z"/></svg>',
};
const MEDIA_NOTE_SVG = '<svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18V6l10-2v12"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="16.5" cy="16" r="2.5"/></svg>';

const MEDIA = {
  now: null,
  spotify: null,
  playlists: [],
  playlistsLoaded: false,
  playlistsLoading: false,
  playlistsError: "",
  openPlaylist: null,
  timer: null,
  tickTimer: null,
  controlScope: "spotify",
  lastBodyKey: "",
  prog: null,
};

function mediaFmtTime(sec) {
  sec = Math.max(0, Math.floor(Number(sec) || 0));
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function mediaArtImg(url) {
  return url ? `<img src="${escapeHtml(url)}" alt="" loading="lazy" />` : MEDIA_NOTE_SVG;
}

function renderOtherMedia(s) {
  const info = [s.artist, s.album].filter(Boolean).join(" · ");
  const time = s.duration ? `${mediaFmtTime(s.position || 0)} / ${mediaFmtTime(s.duration)}` : "";
  return `<div class="media-other">
    <div class="media-other-art">${mediaArtImg(s.thumbnail)}</div>
    <div class="media-other-info">
      <span class="media-app">${escapeHtml(s.app_label || "Media")}${s.status === "paused" ? " · paused" : ""}</span>
      <b>${escapeHtml(s.title || "Unknown media")}</b>
      ${info ? `<span>${escapeHtml(info)}</span>` : ""}
      ${time ? `<span class="media-time">${escapeHtml(time)}</span>` : ""}
    </div>
  </div>`;
}

function renderPlaylistList(sp) {
  if (!sp.connected) {
    const title = sp.configured ? "Spotify is almost ready" : "Spotify isn't connected";
    const msg = sp.configured
      ? "Open Settings and press Connect Spotify to link your account and load your playlists."
      : "Add your Spotify developer credentials in Settings, then connect your account to see every playlist here.";
    return `<div class="media-state">
      <b>${title}</b>
      <p>${msg}</p>
      <p>Anything else playing on this PC still appears here automatically.</p>
      <button class="btn tiny primary" type="button" data-media-act="open-settings">Open Settings</button>
    </div>`;
  }
  if (MEDIA.playlistsLoading && !MEDIA.playlists.length) {
    return `<div class="media-skeleton"></div><div class="media-skeleton"></div><div class="media-skeleton"></div>`;
  }
  if (MEDIA.playlistsError && !MEDIA.playlists.length) {
    return `<div class="media-state err">
      <b>Couldn't load playlists</b>
      <p>${escapeHtml(MEDIA.playlistsError)}</p>
      <button class="btn tiny" type="button" data-media-act="reload-playlists">Retry</button>
    </div>`;
  }
  if (!MEDIA.playlists.length) {
    return `<div class="media-state">
      <b>No playlists yet</b>
      <p>Create a playlist in Spotify, then refresh the list.</p>
      <button class="btn tiny" type="button" data-media-act="reload-playlists">Refresh</button>
    </div>`;
  }
  return MEDIA.playlists.map(p => {
    const count = p.tracks ? `${p.tracks} track${p.tracks === 1 ? "" : "s"}` : "Playlist";
    const uri = p.uri || (p.id ? `spotify:playlist:${p.id}` : "");
    return `<div class="media-row" role="button" tabindex="0" data-media-act="open-playlist" data-id="${escapeHtml(p.id)}" data-name="${escapeHtml(p.name)}" title="Open ${escapeHtml(p.name)}">
      <span class="media-art">${mediaArtImg(p.image)}</span>
      <span class="media-row-text"><b>${escapeHtml(p.name)}</b><span>${escapeHtml(count)}${p.owner ? " · " + escapeHtml(p.owner) : ""}</span></span>
      <button class="media-row-play" type="button" title="Play playlist" data-media-act="play-playlist" data-uri="${escapeHtml(uri)}">${MEDIA_ICONS.play}</button>
    </div>`;
  }).join("");
}

function renderPlaylistTracks() {
  const pl = MEDIA.openPlaylist;
  if (!pl) return "";
  if (pl.loading) {
    return `<div class="media-skeleton"></div><div class="media-skeleton"></div><div class="media-skeleton"></div>`;
  }
  if (pl.error) {
    return `<div class="media-state err">
      <b>Couldn't open playlist</b>
      <p>${escapeHtml(pl.error)}</p>
      <button class="btn tiny" type="button" data-media-act="back-playlists">Back to playlists</button>
    </div>`;
  }
  if (!pl.tracks || !pl.tracks.length) {
    return `<div class="media-state">
      <b>No playable tracks</b>
      <p>This playlist has no streamable tracks for this account.</p>
      <button class="btn tiny" type="button" data-media-act="back-playlists">Back to playlists</button>
    </div>`;
  }
  const context = `spotify:playlist:${pl.id}`;
  return pl.tracks.map(t => `<div class="media-row" role="button" tabindex="0" data-media-act="play-track" data-uri="${escapeHtml(t.uri)}" data-context="${escapeHtml(context)}" title="Play ${escapeHtml(t.name)}">
    <span class="media-art">${mediaArtImg(t.image || pl.image)}</span>
    <span class="media-row-text"><b>${escapeHtml(t.name)}</b><span>${escapeHtml(t.artist || "Unknown artist")}</span></span>
    <span class="media-row-time">${t.duration_ms ? mediaFmtTime(t.duration_ms / 1000) : ""}</span>
  </div>`).join("");
}

function renderMedia() {
  const win = $("#media-window");
  if (!win) return;
  const s = MEDIA.now?.session || null;
  const sp = MEDIA.spotify || { connected: false, configured: false };
  const other = !!(s && !s.is_spotify && s.playing);
  win.dataset.mode = other ? "other" : "spotify";

  const label = $("#media-label"), sub = $("#media-sub"), badge = $("#media-badge");
  const back = $("#media-back"), eq = $("#media-eq"), body = $("#media-body");
  if (label) label.textContent = other ? "NOW PLAYING" : "SPOTIFY";
  if (sub) {
    sub.textContent = other
      ? (s.app_label || "Media")
      : (sp.connected ? (sp.user ? `Connected · ${sp.user}` : "Connected") : "Not connected");
  }
  if (badge) {
    badge.textContent = other ? (s.app_label || "Media") : "Spotify";
    badge.className = "media-badge" + (other ? " other" : (!sp.connected ? " off" : ""));
  }
  if (back) back.classList.toggle("hidden", !(MEDIA.openPlaylist && !other));
  if (eq) eq.classList.toggle("on", !!(s && s.playing));

  let html = "";
  if (other) html = renderOtherMedia(s);
  else if (MEDIA.openPlaylist) html = renderPlaylistTracks();
  else html = renderPlaylistList(sp);

  if (body && html !== MEDIA.lastBodyKey) {
    body.innerHTML = html;
    body.scrollTop = 0;
    MEDIA.lastBodyKey = html;
  }

  const artEl = $("#media-now-art"), titleEl = $("#media-now-title"), artistEl = $("#media-now-artist");
  const prevBtn = $("#media-prev"), toggleBtn = $("#media-toggle"), nextBtn = $("#media-next");
  if (s) {
    if (artEl && artEl.dataset.src !== (s.thumbnail || "")) {
      artEl.innerHTML = mediaArtImg(s.thumbnail);
      artEl.dataset.src = s.thumbnail || "";
    }
    if (titleEl) titleEl.textContent = s.title || "Unknown media";
    if (artistEl) artistEl.textContent = [s.artist, s.album].filter(Boolean).join(" · ") || s.app_label || "";
  } else {
    if (artEl) { artEl.innerHTML = MEDIA_NOTE_SVG; artEl.dataset.src = ""; }
    if (titleEl) titleEl.textContent = "Nothing playing";
    if (artistEl) artistEl.textContent = sp.connected ? "Pick a playlist to start" : "Connect Spotify in Settings";
  }
  if (prevBtn) { prevBtn.disabled = !s; prevBtn.innerHTML = MEDIA_ICONS.prev; }
  if (nextBtn) { nextBtn.disabled = !s; nextBtn.innerHTML = MEDIA_ICONS.next; }
  if (toggleBtn) {
    toggleBtn.disabled = !s;
    toggleBtn.innerHTML = (s && s.playing) ? MEDIA_ICONS.pause : MEDIA_ICONS.play;
    toggleBtn.title = (s && s.playing) ? "Pause" : "Play";
  }
  mediaTickProgress();
}

function updateMediaProgress(s) {
  if (!s || !s.duration) { MEDIA.prog = null; return; }
  MEDIA.prog = {
    pos: Number(s.position) || 0,
    dur: Number(s.duration) || 0,
    playing: !!s.playing,
    at: Date.now(),
  };
}

function mediaTickProgress() {
  const bar = $("#media-progress-bar");
  if (!bar) return;
  const p = MEDIA.prog;
  if (!p || !p.dur) { bar.style.width = "0%"; return; }
  let pos = p.pos + (p.playing ? (Date.now() - p.at) / 1000 : 0);
  pos = Math.max(0, Math.min(p.dur, pos));
  bar.style.width = ((pos / p.dur) * 100).toFixed(2) + "%";
}

function mediaControlScope() {
  const cur = MEDIA.now?.session;
  if (cur) return cur.is_spotify ? "spotify" : "local";
  return MEDIA.controlScope || "spotify";
}

async function mediaControl(action, scope) {
  if (!action) return;
  try {
    const res = await api("/api/media/control", {
      method: "POST",
      body: JSON.stringify({ action, scope: scope || mediaControlScope() }),
    });
    if (!res || res.ok === false) toast((res && res.error) || "Media control failed.", "bad");
    setTimeout(pollMedia, 320);
  } catch (e) { toast(e.message, "bad"); }
}

function mediaToggleAction() {
  const cur = MEDIA.now?.session;
  if (!cur) return;
  mediaControl(cur.playing ? "pause" : "play", cur.is_spotify ? "spotify" : "local");
}

async function mediaPlay(payload) {
  try {
    const res = await api("/api/spotify/play", { method: "POST", body: JSON.stringify(payload) });
    if (!res || res.ok === false) { toast((res && res.error) || "Spotify playback failed.", "bad"); return; }
    toast("Playing on Spotify.", "ok");
    setTimeout(pollMedia, 650);
    setTimeout(pollMedia, 1600);
  } catch (e) { toast(e.message, "bad"); }
}

async function loadMediaPlaylists(force = false) {
  if (MEDIA.playlistsLoading) return;
  if (MEDIA.playlistsLoaded && !force) return;
  MEDIA.playlistsLoading = true;
  MEDIA.playlistsError = "";
  renderMedia();
  try {
    const res = await api("/api/spotify/playlists");
    if (!res || res.ok === false) throw new Error((res && res.error) || "Could not load playlists.");
    MEDIA.playlists = res.items || [];
    MEDIA.playlistsLoaded = true;
  } catch (e) {
    MEDIA.playlistsError = e.message || "Could not load playlists.";
  } finally {
    MEDIA.playlistsLoading = false;
    renderMedia();
  }
}

async function openMediaPlaylist(id, name) {
  if (!id) return;
  MEDIA.openPlaylist = { id, name, tracks: [], loading: true, error: "" };
  renderMedia();
  try {
    const res = await api(`/api/spotify/playlist/${encodeURIComponent(id)}/tracks`);
    if (!res || res.ok === false) throw new Error((res && res.error) || "Could not load playlist.");
    if (MEDIA.openPlaylist && MEDIA.openPlaylist.id === id) {
      MEDIA.openPlaylist = {
        id,
        name: res.name || name,
        image: res.image || "",
        tracks: res.tracks || [],
        loading: false,
        error: "",
      };
    }
  } catch (e) {
    if (MEDIA.openPlaylist && MEDIA.openPlaylist.id === id) {
      MEDIA.openPlaylist = { ...MEDIA.openPlaylist, loading: false, error: e.message || "Could not load playlist." };
    }
  }
  renderMedia();
}

async function onMediaBodyClick(e) {
  const el = e.target.closest?.("[data-media-act]");
  if (!el) return;
  e.preventDefault();
  e.stopPropagation();
  const act = el.dataset.mediaAct;
  if (act === "open-settings") {
    const m = $("#settings-modal");
    if (m) m.classList.remove("hidden");
    await openSettings();
    return;
  }
  if (act === "reload-playlists") {
    MEDIA.playlistsLoaded = false;
    await loadMediaPlaylists(true);
    return;
  }
  if (act === "back-playlists") {
    MEDIA.openPlaylist = null;
    renderMedia();
    return;
  }
  if (act === "open-playlist") {
    await openMediaPlaylist(el.dataset.id, el.dataset.name || "Playlist");
    return;
  }
  if (act === "play-playlist") {
    if (el.dataset.uri) await mediaPlay({ context_uri: el.dataset.uri });
    return;
  }
  if (act === "play-track") {
    await mediaPlay({ context_uri: el.dataset.context || "", offset_uri: el.dataset.uri || "" });
  }
}

async function pollMedia() {
  const lock = $("#lock");
  if (lock && !lock.classList.contains("hidden")) return;
  try {
    const data = await api("/api/media/now");
    MEDIA.now = data;
    const sp = data.spotify || { connected: false, configured: false };
    const wasConnected = MEDIA.spotify ? !!MEDIA.spotify.connected : false;
    MEDIA.spotify = sp;
    if (!sp.connected) {
      if (wasConnected || MEDIA.playlists.length || MEDIA.openPlaylist) {
        MEDIA.playlists = [];
        MEDIA.playlistsLoaded = false;
        MEDIA.playlistsLoading = false;
        MEDIA.openPlaylist = null;
        MEDIA.playlistsError = "";
      }
    } else if (!MEDIA.playlistsLoaded && !MEDIA.playlistsLoading) {
      loadMediaPlaylists();
    }
    updateMediaProgress(data.session || null);
    renderMedia();
  } catch { /* polling is best-effort */ }
}

function startMediaPolling() {
  if (MEDIA.timer) clearInterval(MEDIA.timer);
  pollMedia();
  MEDIA.timer = setInterval(() => {
    if (!document.hidden) pollMedia();
  }, 2000);
  if (!MEDIA.tickTimer) MEDIA.tickTimer = setInterval(mediaTickProgress, 500);
}

async function refreshSpotifyStatus() {
  const el = $("#spotify-status");
  if (!el) return;
  try {
    const s = await api("/api/spotify/status");
    el.textContent = s.connected
      ? `Connected${s.user ? " as " + s.user : ""}`
      : (s.configured ? "Configured, not connected." : "Not connected.");
    if (s.has_client) {
      const inp = $("#set-spotify-client-id");
      if (inp) inp.placeholder = "Client ID saved (leave blank to keep)";
    }
    if (s.redirect_uri) {
      SPOTIFY_REDIRECT_URI = s.redirect_uri;
      const ru = $("#spotify-redirect-uri");
      if (ru) ru.textContent = s.redirect_uri;
      const gm = $("#spotify-setup-modal");
      if (gm && !gm.classList.contains("hidden")) renderSpotifySetup();
    }
    const connectedChanged = MEDIA.spotify ? !!MEDIA.spotify.connected !== !!s.connected : false;
    MEDIA.spotify = { ...(MEDIA.spotify || {}), ...s };
    if (connectedChanged) pollMedia();
    else renderMedia();
  } catch {
    el.textContent = "Could not load Spotify status.";
  }
}

function bindMedia() {
  const body = $("#media-body");
  if (body) {
    body.addEventListener("click", onMediaBodyClick);
    body.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" && e.key !== " ") return;
      const el = e.target.closest?.(".media-row[data-media-act]");
      if (el) { e.preventDefault(); el.click(); }
    });
  }
  const back = $("#media-back");
  if (back) back.onclick = () => { MEDIA.openPlaylist = null; renderMedia(); };
  const prev = $("#media-prev"), next = $("#media-next"), toggle = $("#media-toggle");
  if (prev) prev.onclick = () => mediaControl("previous");
  if (next) next.onclick = () => mediaControl("next");
  if (toggle) toggle.onclick = () => mediaToggleAction();

  const sc = $("#spotify-connect");
  if (sc) sc.onclick = async () => {
    const client_id = $("#set-spotify-client-id")?.value.trim() || "";
    const client_secret = $("#set-spotify-client-secret")?.value.trim() || "";
    try {
      if (client_id || client_secret) {
        const cfg = {};
        if (client_id) cfg.client_id = client_id;
        if (client_secret) cfg.client_secret = client_secret;
        await api("/api/spotify/config", { method: "POST", body: JSON.stringify(cfg) });
      }
      const res = await api("/api/spotify/connect");
      const ru = $("#spotify-redirect-uri");
      if (ru && res.redirect_uri) ru.textContent = res.redirect_uri;
      if (res.redirect_uri) SPOTIFY_REDIRECT_URI = res.redirect_uri;
      if (res.url) window.open(res.url, "_blank");
      toast("Spotify sign-in opened in browser. Finish consent, then PIXI connects automatically.", "ok");
    } catch (e) { toast(e.message, "bad"); }
  };
  const sd = $("#spotify-disconnect");
  if (sd) sd.onclick = async () => {
    try {
      await api("/api/spotify/disconnect", { method: "POST" });
      MEDIA.playlists = [];
      MEDIA.playlistsLoaded = false;
      MEDIA.playlistsLoading = false;
      MEDIA.openPlaylist = null;
      MEDIA.playlistsError = "";
      MEDIA.spotify = { ...(MEDIA.spotify || {}), connected: false };
      renderMedia();
      toast("Spotify disconnected.", "ok");
      await refreshSpotifyStatus();
    } catch (e) { toast(e.message, "bad"); }
  };
  renderMedia();
}

/* ------------------------------------------------------------------ */
/* application ribbon (Electron desktop shell) */
/* ------------------------------------------------------------------ */
let _ribbonLoaded = false;

/* Embedded applications: the native app window is parented inside
   #world-app-viewport, while #world-app-host carries the small toolbar
   (maximize / close). Original world content stays in the DOM underneath. */
const WORLD_APP = {
  app: null,
  opening: false,
  observer: null,
  watchersBound: false,
  layoutFrame: 0,
  layoutBusy: false,
  layoutAgain: false,
  mutationObserver: null,
  watchTimer: 0,
};

function embeddedAppsAvailable() {
  const d = window.pixiDesktop;
  return !!(d && d.isElectron
    && typeof d.openEmbeddedApp === "function"
    && typeof d.layoutEmbeddedApp === "function"
    && typeof d.maximizeEmbeddedApp === "function"
    && typeof d.closeEmbeddedApp === "function");
}

function arModeActive() {
  return document.body.classList.contains("ar-mode");
}

/* In AR mode the embedded-app host lives inside the map card itself (no
   separate app box). In Character Workspace it is clipped to the rendered
   office floor (#ws-floor). Everywhere else it returns to the Your World
   panel. The DOM node (and the native window it tracks) is reused, never
   recreated. */
function mountWorldAppHostForMode() {
  const host = $("#world-app-host");
  if (!host) return;
  const card = $("#ar-map-card");
  const panel = document.querySelector(".world-panel");
  const floor = $("#ws-floor");
  const classicActive = document.body.classList.contains("classic");
  const hostShown = !host.classList.contains("hidden");
  if (arModeActive() && card) {
    if (host.parentElement !== card) card.appendChild(host);
    const cardHasApp = hostShown && (!!WORLD_APP.app || WORLD_APP.opening);
    const wasApp = card.classList.contains("has-app");
    card.classList.toggle("has-app", cardHasApp);
    if (cardHasApp) {
      try { window.ARView?.hideVisual?.(); } catch { /* ignore */ }
    }
    document.body.classList.toggle("ar-app-open", cardHasApp);
    if (floor) floor.classList.remove("has-app");
    document.body.classList.remove("classic-app-open");
    if (cardHasApp) {
      card.classList.remove("hidden");
    } else if (wasApp) {
      try { window.ARView?.showMap?.(true); } catch { /* ignore */ }
    }
  } else if (classicActive && floor) {
    if (host.parentElement !== floor) floor.appendChild(host);
    const floorHasApp = hostShown && (!!WORLD_APP.app || WORLD_APP.opening);
    floor.classList.toggle("has-app", floorHasApp);
    document.body.classList.toggle("classic-app-open", floorHasApp);
    if (card) card.classList.remove("has-app");
    document.body.classList.remove("ar-app-open");
  } else {
    if (panel && host.parentElement !== panel) panel.appendChild(host);
    if (card) card.classList.remove("has-app");
    if (floor) floor.classList.remove("has-app");
    document.body.classList.remove("ar-app-open");
    document.body.classList.remove("classic-app-open");
  }
}

function measureWorldAppViewport() {
  const host = $("#world-app-host");
  const viewport = $("#world-app-viewport");
  const lock = $("#lock");
  const appRoot = $("#app");
  const blockingOverlay = !!document.querySelector(".modal:not(.hidden), #onboard:not(.hidden)");
  let visible = !!host && !!viewport
    && !host.classList.contains("hidden")
    && !(lock && !lock.classList.contains("hidden"))
    && !(appRoot && appRoot.classList.contains("hidden"))
    && !blockingOverlay
    && document.visibilityState !== "hidden";
  if (!viewport) return { x: 0, y: 0, width: 0, height: 0, visible: false, alpha: 255 };
  const r = viewport.getBoundingClientRect();
  if (!(r.width > 1 && r.height > 1)) visible = false;
  const scale = window.devicePixelRatio || 1;
  // Embedded apps use the same opaque native clipping in every mode (including
  // AR).  Layered alpha on a reparented child breaks visibility/input on Windows.
  const alpha = 255;
  return {
    x: Math.round(r.left * scale),
    y: Math.round(r.top * scale),
    width: Math.round(r.width * scale),
    height: Math.round(r.height * scale),
    visible,
    alpha,
  };
}

/* Screen-physical bounds of the rendered application viewport.  The embedded
   window is positioned relative to the Electron web contents, while desktop
   automation clicks physical screen pixels; offset the viewport rect by the
   main window's content-area origin (physical pixels). */
async function measureWorldAppScreenBounds(rect) {
  const r = rect || measureWorldAppViewport();
  let ox = 0;
  let oy = 0;
  try {
    const d = window.pixiDesktop;
    if (d && typeof d.contentOrigin === "function") {
      const origin = await d.contentOrigin();
      if (origin && Number.isFinite(Number(origin.x)) && Number.isFinite(Number(origin.y))) {
        ox = Math.round(Number(origin.x));
        oy = Math.round(Number(origin.y));
      }
    }
  } catch { /* fall back to web-contents coordinates */ }
  return {
    x: Math.round(r.x + ox),
    y: Math.round(r.y + oy),
    width: Math.round(r.width),
    height: Math.round(r.height),
  };
}

function scheduleWorldAppLayout() {
  if (!WORLD_APP.app) return;
  if (WORLD_APP.layoutFrame) return;
  WORLD_APP.layoutFrame = requestAnimationFrame(async () => {
    WORLD_APP.layoutFrame = 0;
    if (!WORLD_APP.app) return;
    if (WORLD_APP.layoutBusy) {
      WORLD_APP.layoutAgain = true;
      return;
    }
    WORLD_APP.layoutBusy = true;
    try {
      const rect = measureWorldAppViewport();
      const res = await window.pixiDesktop.layoutEmbeddedApp(rect);
      if (res && res.embedded === false && WORLD_APP.app) {
        // The application window closed itself (or disappeared).
        clearWorldAppUi();
      }
    } catch { /* layout will retry on the next resize */ }
    finally {
      WORLD_APP.layoutBusy = false;
      if (WORLD_APP.layoutAgain) {
        WORLD_APP.layoutAgain = false;
        scheduleWorldAppLayout();
      }
    }
  });
}

function bindWorldAppWatchers() {
  bindWorldAppWatchers._done = true;
  window.addEventListener("resize", scheduleWorldAppLayout);
  document.addEventListener("visibilitychange", scheduleWorldAppLayout);
  if (typeof MutationObserver === "function" && !WORLD_APP.mutationObserver) {
    const mo = new MutationObserver(() => scheduleWorldAppLayout());
    for (const sel of ["#lock", "#app", "#onboard", ".modal"]) {
      document.querySelectorAll(sel).forEach((el) => {
        mo.observe(el, { attributes: true, attributeFilter: ["class", "style"] });
      });
    }
    WORLD_APP.mutationObserver = mo;
  }
}

function attachWorldAppObserver() {
  if (typeof ResizeObserver !== "function") return;
  const viewport = $("#world-app-viewport");
  const panel = document.querySelector(".world-panel");
  if (!viewport) return;
  if (!WORLD_APP.observer) {
    WORLD_APP.observer = new ResizeObserver(() => scheduleWorldAppLayout());
  }
  WORLD_APP.observer.disconnect();
  WORLD_APP.observer.observe(viewport);
  if (panel) WORLD_APP.observer.observe(panel);
}

function setWorldAppBar(app) {
  const title = $("#world-app-title");
  if (title) title.textContent = app?.name || "Application";
  const icon = $("#world-app-icon");
  if (icon) {
    if (app?.icon) {
      icon.src = app.icon;
      icon.classList.remove("hidden");
    } else {
      icon.removeAttribute("src");
      icon.classList.add("hidden");
    }
  }
}

function setWorldAppButtonsDisabled(disabled) {
  const host = $("#world-app-host");
  if (!host) return;
  host.querySelectorAll(".world-app-btn").forEach((btn) => { btn.disabled = !!disabled; });
}

function setWorldAppLoading(show, text) {
  const loading = $("#world-app-loading");
  if (loading) loading.classList.toggle("hidden", !show);
  if (text) {
    const label = $("#world-app-loading-text");
    if (label) label.textContent = text;
  }
}

let _secondDesktopStream = null;

async function startSecondDesktopStream() {
  const video = $("#world-desktop-video");
  if (!video) return false;
  if (_secondDesktopStream) {
    const alive = _secondDesktopStream.getVideoTracks().some((t) => t.readyState === "live");
    if (alive) {
      if (video.srcObject !== _secondDesktopStream) video.srcObject = _secondDesktopStream;
      video.classList.remove("hidden");
      try { await video.play(); } catch (_) {}
      return true;
    }
    stopSecondDesktopStream();
  }
  if (!navigator.mediaDevices || typeof navigator.mediaDevices.getDisplayMedia !== "function") {
    return false;
  }
  try {
    const stream = await navigator.mediaDevices.getDisplayMedia({
      video: { frameRate: { ideal: 24, max: 30 } },
      audio: false,
    });
    _secondDesktopStream = stream;
    video.srcObject = stream;
    video.classList.remove("hidden");
    try { await video.play(); } catch (_) {}
    stream.getVideoTracks().forEach((track) => {
      track.addEventListener("ended", () => {
        if (_secondDesktopStream === stream) {
          _secondDesktopStream = null;
          video.srcObject = null;
          video.classList.add("hidden");
        }
      });
    });
    return true;
  } catch (err) {
    console.warn("second-desktop stream failed:", err);
    return false;
  }
}

function stopSecondDesktopStream() {
  const video = $("#world-desktop-video");
  if (_secondDesktopStream) {
    try {
      _secondDesktopStream.getTracks().forEach((t) => t.stop());
    } catch (_) {}
    _secondDesktopStream = null;
  }
  if (video) {
    try { video.pause(); } catch (_) {}
    video.srcObject = null;
    video.classList.add("hidden");
  }
}

function clearWorldAppUi() {
  stopSecondDesktopStream();
  if (WORLD_APP.observer) {
    WORLD_APP.observer.disconnect();
    WORLD_APP.observer = null;
  }
  if (WORLD_APP.layoutFrame) {
    cancelAnimationFrame(WORLD_APP.layoutFrame);
    WORLD_APP.layoutFrame = 0;
  }
  WORLD_APP.layoutAgain = false;
  if (WORLD_APP.watchTimer) {
    clearInterval(WORLD_APP.watchTimer);
    WORLD_APP.watchTimer = 0;
  }
  WORLD_APP.app = null;
  WORLD_APP.opening = false;
  document.body.classList.remove("app-opened");
  const host = $("#world-app-host");
  if (host) {
    host.classList.add("hidden");
    host.classList.remove("desktop-mode");
  }
  reportDesktopMode(false);
  mountWorldAppHostForMode();
  if (WORLD_APP.app) scheduleWorldAppLayout();
  setWorldAppButtonsDisabled(false);
}

async function waitForWorldMorph() {
  const bridge = $("#bridge");
  if (!bridge) return;
  await new Promise((resolve) => {
    let done = false;
    const finish = () => {
      if (done) return;
      done = true;
      bridge.removeEventListener("transitionend", onEnd);
      resolve();
    };
    const onEnd = (ev) => {
      if (ev.target === bridge && (ev.propertyName === "grid-template-columns" || ev.propertyName === "grid-template-rows")) {
        finish();
      }
    };
    bridge.addEventListener("transitionend", onEnd);
    setTimeout(finish, 450);
  });
}

async function openAppInWorldPanel(app) {
  const desktop = window.pixiDesktop;
  if (!desktop) return;

  // Older preload builds don't expose the embedding IPC: keep plain launch.
  if (!embeddedAppsAvailable()) {
    try {
      const res = await desktop.launchApp({ appId: app.appId, launch: app.launch, exe: app.exe });
      if (res && res.ok === false) {
        if (typeof toast === "function") toast(res.error || "Could not open app", "bad");
        else console.warn("launch failed:", res.error);
        return { ok: false, fallback: false, error: res.error || "Could not open app" };
      }
      return { ok: true, fallback: true, embedded: false, bounds: null, hwnd: 0, pid: 0 };
    } catch (err) {
      if (typeof toast === "function") toast("Could not open app: " + err.message, "bad");
      else console.warn("launch failed:", err);
      return { ok: false, fallback: false, error: err && err.message ? err.message : String(err) };
    }
  }

  if (WORLD_APP.opening) return;

  const host = $("#world-app-host");
  if (!host) return;

  const alreadyOpen = !!WORLD_APP.app;
  WORLD_APP.opening = true;
  const isDesktopApp = !!(app && (app.launch === "desktop" || app.id === "__desktop__"));
  // The embedded application box and Second Desktop view are the same live
  // Monitor 2 mirror; clicking an app in the ribbon is just a fast launcher
  // that opens that app maximized on Monitor 2 without closing prior apps.
  document.body.classList.add("app-opened");
  setWorldAppBar(app);
  host.classList.add("desktop-mode");
  reportDesktopMode(true);
  if (!alreadyOpen) {
    setWorldAppLoading(true, isDesktopApp
      ? "Connecting second desktop..."
      : "Opening " + (app.name || "application") + " maximized on second desktop...");
  }
  setWorldAppButtonsDisabled(true);
  host.classList.remove("hidden");
  mountWorldAppHostForMode();
  bindWorldAppWatchers();

  if (!alreadyOpen) {
    await waitForWorldMorph();
    await new Promise((resolve) => {
      requestAnimationFrame(() => requestAnimationFrame(resolve));
    });
  }

  const rect = measureWorldAppViewport();
  try {
    // Start hardware-accelerated Monitor 2 live feed inside <video> right away
    // (no cross-process Win32 popup window, so Electron/PowerShell never hang).
    const streamPromise = startSecondDesktopStream();
    const res = await desktop.openEmbeddedApp({
      app: {
        appId: app.appId || "",
        launch: app.launch || "shell",
        exe: app.exe || "",
        targetExe: app.targetExe || "",
        name: app.name || "",
      },
      rect: {
        x: rect.x, y: rect.y, width: rect.width, height: rect.height,
        visible: rect.visible !== false,
        alpha: (typeof rect.alpha === "number") ? rect.alpha : 255,
      },
      thumbnail: false,
      scale: 1,
    });
    await streamPromise;
    if (res && res.ok) {
      WORLD_APP.app = app;
      WORLD_APP.lastApp = app;
      WORLD_APP.opening = false;
      setWorldAppLoading(false);
      setWorldAppButtonsDisabled(false);
      mountWorldAppHostForMode();
      const screenBounds = await measureWorldAppScreenBounds(rect);
      return {
        ok: true, embedded: true, fallback: false,
        bounds: screenBounds,
        mode: arModeActive() ? "ar" : (document.body.classList.contains("classic") ? "classic" : "new"),
        hwnd: Number(res.hwnd || 0), pid: Number(res.pid || 0),
      };
    }
    const fellBack = !!(res && res.fallback);
    clearWorldAppUi();
    if (fellBack) {
      toast((app.name || "Application") + " opened in its own window.", "ok");
    } else {
      toast((res && res.error) || ("Could not open " + (app.name || "application")), "bad");
    }
    if (fellBack && res && res.bounds) {
      return {
        ok: true, embedded: false, fallback: true, bounds: res.bounds,
        hwnd: Number(res.hwnd || 0), pid: Number(res.pid || 0),
      };
    }
    return { ok: false, fallback: fellBack, embedded: false, error: (res && res.error) || "", bounds: (res && res.bounds) || null };
  } catch (err) {
    clearWorldAppUi();
    toast("Could not open " + (app.name || "application") + ": " + (err && err.message ? err.message : err), "bad");
    return { ok: false, fallback: false, embedded: false, error: err && err.message ? err.message : String(err) };
  }
}

async function closeWorldApp() {
  // Closing the embedded view box simply closes PIXI's Monitor 2 preview
  // (stopping the live video stream and un-morphing PIXI) without killing
  // applications running on Monitor 2.
  clearWorldAppUi();
}

/* Re-show/re-clip the last application opened in the world/AR box. */
async function reopenWorldApp() {
  if (WORLD_APP.app) {
    const card = document.querySelector("#ar-map-card");
    if (card) { card.classList.remove("hidden"); card.classList.add("has-app"); }
    try { window.ARView?.hideVisual?.(); } catch { /* ignore */ }
    mountWorldAppHostForMode();
    return true;
  }
  const app = WORLD_APP.lastApp;
  if (!app) return false;
  const res = await openAppInWorldPanel(app);
  return !!(res && res.ok !== false);
}
window.reopenWorldApp = reopenWorldApp;

async function maximizeWorldApp() {
  const desktop = window.pixiDesktop;
  if (!desktop || typeof desktop.maximizeEmbeddedApp !== "function") return;
  if (!WORLD_APP.app) return;
  let res = null;
  try {
    res = await desktop.maximizeEmbeddedApp();
  } catch (err) {
    res = { ok: false, error: err && err.message ? err.message : String(err) };
  }
  clearWorldAppUi();
  if (res && res.ok === false) {
    if (typeof toast === "function") toast(res.error || "Could not open application in a window", "bad");
  }
}

function bindWorldAppToolbar() {
  const closeBtn = $("#world-app-close");
  if (closeBtn) closeBtn.onclick = () => { closeWorldApp(); };
  const maxBtn = $("#world-app-maximize");
  if (maxBtn) maxBtn.onclick = () => { maximizeWorldApp(); };
}

const DESKTOP_APP_ENTRY = Object.freeze({
  id: '__desktop__',
  name: 'Second Desktop (NOCA)',
  appId: '__desktop__',
  launch: 'desktop',
  kind: 'desktop',
  exe: '',
  icon: 'data:image/svg+xml;utf8,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="#7dd3fc" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8"/><path d="M12 17v4"/></svg>'),
});

function renderApplicationRibbon(apps) {
  const ribbon = $("#app-ribbon");
  if (!ribbon) return;
  ribbon.innerHTML = "";
  const list = [DESKTOP_APP_ENTRY].concat(Array.isArray(apps) ? apps : []);
  if (!list.length) {
    const empty = document.createElement("div");
    empty.className = "app-ribbon-empty";
    empty.textContent = "No applications";
    ribbon.appendChild(empty);
    return;
  }
  for (const app of list) {
    if (!app || !app.name) continue;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "app-ribbon-item";
    btn.title = app.name || "Application";
    btn.dataset.appId = app.id || "";
    btn.setAttribute("aria-label", "Open " + (app.name || "application"));
    if (app.icon) {
      const img = document.createElement("img");
      img.src = app.icon;
      img.alt = "";
      img.draggable = false;
      btn.appendChild(img);
    } else {
      const fallback = document.createElement("span");
      fallback.className = "app-ribbon-fallback";
      fallback.textContent = String(app.name || "?").trim().charAt(0).toUpperCase() || "?";
      btn.appendChild(fallback);
    }
    btn.addEventListener("click", () => {
      openAppInWorldPanel(app);
    });
    ribbon.appendChild(btn);
  }
}

async function initApplicationRibbon() {
  bindWorldAppToolbar();
  if (_ribbonLoaded) return;
  _ribbonLoaded = true;
  const ribbon = $("#app-ribbon");
  if (!ribbon) return;
  const desktop = window.pixiDesktop;
  if (!desktop || !desktop.isElectron || typeof desktop.listInstalledApps !== "function") {
    ribbon.classList.add("hidden");
    return;
  }
  try {
    const apps = await desktop.listInstalledApps();
    S.installedApps = Array.isArray(apps) ? apps : [];
    renderApplicationRibbon(apps);
    try { window.ARView?.setApps?.(S.installedApps); } catch (_) {}
    try {
      await fetch("/api/apps/catalog", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          apps: (Array.isArray(apps) ? apps : []).map((a) => ({
            id: a.id, name: a.name, appId: a.appId, kind: a.kind,
            launch: a.launch, exe: a.exe, targetExe: a.targetExe || "",
          })),
        }),
      });
    } catch (_) { /* backend can still read the ribbon list directly */ }
  } catch (err) {
    console.warn("application ribbon failed to load apps:", err);
    renderApplicationRibbon([]);
  }
}

async function boot() {
  bind();
  initOrb();
  loadLaptopVoices();
  initApplicationRibbon();
  try {
    const wc = JSON.parse(localStorage.getItem("pixi_weather") || "null");
    if (wc && Date.now() - Number(wc.ts || 0) < 30 * 60 * 1000) {
      if (wc.temp != null) S.weatherTemp = Math.round(Number(wc.temp));
      if (wc.code != null) S.weatherCode = Number(wc.code);
      renderWeatherText();
    }
  } catch { /* ignore malformed cache */ }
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

window.pixiSpeakText = (text, opts) => { try { speak(text, null, opts || {}); } catch (e) { console.warn("TTS failed", e); } };
window.pixiSpeakSequence = (turns, opts) => { try { speakSequence(turns, opts || {}); } catch (e) { console.warn("TTS sequence failed", e); } };
window.pixiStopSpeech = () => { try { stopSpeech(); } catch (e) { /* noop */ } };

window.addEventListener("load", boot);


