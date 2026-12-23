/* ==========================================================================
   PIXI AR / VR view
   Vanilla port of the former Next.js AR map HUD. Talks to /api/ar/* and the
   shared PIXI WebSocket so phone hardware, camera, geolocation, Overpass /
   Photon / OSRM results and the OpenCode command brain work inside desktop
   PIXI without any build step.
   ========================================================================== */
(function () {
  "use strict";

  const $ = (sel) => document.querySelector(sel);
  const esc = (v) => String(v == null ? "" : v)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");

  const AR = {
    active: false,
    bootstrapped: false,
    applying: false,
    apps: [],
    boxMode: "map",
    visual: null,
    visualTimer: 0,
    loc: { lat: null, lng: null, accuracy: 0, source: "", updatedAt: 0, key: "" },
    geoWatch: null,
    geoAsked: false,
    resTimer: 0,
    resultsQuery: "",
    results: [],
    resultsSeq: 0,
    resultsAt: 0,
    focusedResult: -1,
    resultMarkers: [],
    autoFitResults: false,
    sessionId: "",
    history: [],
    map: null,
    mapTile: null,
    mapReady: false,
    mapVisible: false,
    mapUserMoved: false,
    cameraStreamDeviceId: "",
    cameraError: "",
    smartCameraDeviceId: "",
    youMarker: null,
    destMarker: null,
    routeLayer: null,
    searchLayer: null,
    route: null,
    routeStepIdx: 0,
    heading: 0,
    headingAt: 0,
    headingSource: "none",
    arrowAngle: null,
    destTimer: 0,
    destSeq: 0,
    destResults: [],
    devices: [],
    hardware: "transparent",
    hardwareTouched: false,
    hardwareFirstPick: true,
    cameraStream: null,
    cameraGen: 0,
    mobile: {
      code: "", token: "", url: "", lanIp: "", port: 8767,
      paired: false, connected: false, device: "", lastSeen: 0, expiresAt: 0,
      frameAt: 0, poll: 0, everConnected: false, modalOpen: false,
    },
    mic: null,
    recPtr: false,
    speechRec: null,
    transcript: "",
    interim: "",
    busy: false,
    replyTimer: 0,
    liveReply: null,
    replyOpen: false,
    section: "camera",
    dockOpen: false,
    tool: "menu",
    clockTimer: 0,
    mapRO: null,
  };

  const TOOL_META = {
    location: { title: "Places & Location", kicker: "LOCATION MODULE", badge: "LIVE" },
    navigation: { title: "Navigation", kicker: "ROUTE MODULE", badge: "ROUTE" },
  };

  const EMPTY_RESULTS = "Search, speak, or tap a category. Results are matched to the closest places from your connected device's location.";
  const MAP_ZOOM = 16;

  /* ------------------------------------------------------------------ */
  /* math helpers                                                        */
  /* ------------------------------------------------------------------ */
  function norm360(deg) { return ((Number(deg) || 0) % 360 + 360) % 360; }
  function haversine(a, b) {
    const R = 6371000, toRad = Math.PI / 180;
    const lat1 = a.lat * toRad, lat2 = b.lat * toRad;
    const dLat = lat2 - lat1, dLng = (b.lng - a.lng) * toRad;
    const h = Math.sin(dLat / 2) ** 2 + Math.cos(lat1) * Math.cos(lat2) * Math.sin(dLng / 2) ** 2;
    return 2 * R * Math.asin(Math.min(1, Math.sqrt(h)));
  }
  function bearing(a, b) {
    const toRad = Math.PI / 180;
    const lat1 = a.lat * toRad, lat2 = b.lat * toRad, dLng = (b.lng - a.lng) * toRad;
    const y = Math.sin(dLng) * Math.cos(lat2);
    const x = Math.cos(lat1) * Math.sin(lat2) - Math.sin(lat1) * Math.cos(lat2) * Math.cos(dLng);
    return norm360(Math.atan2(y, x) * 180 / Math.PI);
  }
  function formatDist(m) {
    const n = Number(m) || 0;
    if (n < 1000) return Math.max(0, Math.round(n)) + " m";
    return (n / 1000).toFixed(n >= 10000 ? 0 : 1) + " km";
  }
  function compassPoint(deg) {
    return ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][Math.round(norm360(deg) / 45) % 8];
  }
  function validCoords(lat, lng) {
    if (lat === null || lat === undefined || lat === "" || lng === null || lng === undefined || lng === "") return false;
    const a = Number(lat), b = Number(lng);
    return Number.isFinite(a) && Number.isFinite(b) && Math.abs(a) <= 90 && Math.abs(b) <= 180;
  }
  function fmtCoord(n) {
    return (typeof n === "number" && Number.isFinite(n)) ? n.toFixed(6) : "--.------";
  }
  function shortText(s, n) {
    s = String(s || "").replace(/\s+/g, " ").trim();
    return s.length > n ? s.slice(0, n - 1).trimEnd() + "…" : s;
  }

  /* ------------------------------------------------------------------ */
  /* reply + status UI                                                   */
  /* ------------------------------------------------------------------ */
  function renderChat() {
    const log = $("#ar-chat-log");
    if (!log) return;
    const nearBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 48;
    const entries = AR.history || [];
    let html = "";
    if (!entries.length && !(AR.replyOpen && AR.liveReply)) {
      html = '<div class="ar-chat-hint">Ask PIXI anything, or hold the mic to talk.</div>';
    } else {
      entries.forEach((h) => {
        const role = h.role === "user" ? "user" : "assistant";
        const badge = role === "assistant" && h.badge
          ? `<span class="ar-msg-badge">${esc(h.badge)}</span>` : "";
        html += `<div class="ar-msg ${role}">${badge}<p>${esc(h.text)}</p></div>`;
      });
      if (AR.replyOpen && AR.liveReply) {
        html += `<div class="ar-msg assistant live"><span class="ar-msg-badge">${esc(AR.liveReply.badge || "PIXI")}</span><p>${esc(AR.liveReply.text)}</p></div>`;
      }
    }
    log.innerHTML = html;
    if (nearBottom) log.scrollTop = log.scrollHeight;
    renderChatPlaces();
  }
  function renderChatPlaces() {
    const box = $("#ar-chat-places");
    if (!box) return;
    const list = (!AR.route && Array.isArray(AR.results))
      ? AR.results.map((p, idx) => ({ p, idx }))
        .filter((x) => x.p && x.p.location && validCoords(x.p.location.lat, x.p.location.lng))
        .slice(0, 10)
      : [];
    if (!list.length) {
      box.classList.add("hidden");
      box.innerHTML = "";
      return;
    }
    box.classList.remove("hidden");
    box.innerHTML = '<span class="ar-chat-places-label">Marked ' + list.length + '</span>' + list.map(({ p, idx }) => {
      const dist = p.distanceText ? `<em>${esc(p.distanceText)}</em>` : "";
      const active = idx === AR.focusedResult ? " active" : "";
      return `<button type="button" class="ar-place-pill${active}" data-place-idx="${idx}" title="Show ${esc(p.name)} on the map"><i></i>${esc(shortText(p.name, 30))}${dist}</button>`;
    }).join("");
  }
  function applyResultFocusUI() {
    if (!AR.mapReady || !AR.map) return;
    const idx = (!AR.route && AR.focusedResult >= 0) ? AR.focusedResult : -1;
    AR.resultMarkers.forEach((m, i) => {
      const el = m && typeof m.getElement === "function" ? m.getElement() : null;
      if (el) el.classList.toggle("ar-pin-active", i === idx);
      if (i === idx && typeof m.openTooltip === "function") {
        try { m.openTooltip(); } catch { /* ignore */ }
      }
    });
    document.querySelectorAll("#ar-results .ar-result").forEach((el) => {
      const on = Number(el.dataset.idx) === idx;
      el.classList.toggle("active", on);
      if (on && typeof el.scrollIntoView === "function") el.scrollIntoView({ block: "nearest" });
    });
  }
  function fitSearchResults() {
    if (!AR.mapReady || !AR.map || AR.route || !AR.results.length || AR.focusedResult >= 0) return;
    const pts = [];
    if (validCoords(AR.loc.lat, AR.loc.lng)) pts.push([AR.loc.lat, AR.loc.lng]);
    // Fit around the user and the nearest few results so the map stays at a
    // readable neighbourhood scale; far results stay marked and clickable as
    // pills in the chat box.
    AR.results.slice(0, 4).forEach((p) => {
      if (p && p.location && validCoords(p.location.lat, p.location.lng)) {
        pts.push([Number(p.location.lat), Number(p.location.lng)]);
      }
    });
    if (!pts.length) return;
    try {
      if (pts.length === 1) {
        AR.map.setView(pts[0], MAP_ZOOM, { animate: false });
      } else {
        const bounds = window.L.latLngBounds(pts);
        AR.map.fitBounds(bounds, { padding: [32, 32], maxZoom: MAP_ZOOM, animate: false });
        if ((AR.map.getZoom() || MAP_ZOOM) < 14) {
          AR.map.setView(bounds.getCenter(), 14, { animate: false });
        }
      }
    } catch { /* ignore */ }
  }
  async function focusPlaceOnMap(place) {
    if (!place || !place.location || !validCoords(place.location.lat, place.location.lng)) return;
    const idx = AR.results.indexOf(place);
    AR.focusedResult = idx;
    AR.autoFitResults = false;
    try {
      if ($("#ar-map-card")?.classList.contains("has-app") && typeof window.closeWorldApp === "function") {
        await window.closeWorldApp();
      }
    } catch { /* ignore */ }
    AR.tool = "menu";
    AR.section = AR.route ? "navigation" : "camera";
    renderSectionUI();
    AR.mapUserMoved = false;
    showMap(true);
    const ll = [Number(place.location.lat), Number(place.location.lng)];
    const move = () => {
      if (!AR.mapReady || !AR.map) return;
      try {
        if (AR.focusedResult === idx) {
          AR.map.setView(ll, Math.max(AR.map.getZoom() || MAP_ZOOM, MAP_ZOOM), { animate: true });
        }
        applyResultFocusUI();
      } catch { /* ignore */ }
    };
    setTimeout(move, 60);
    renderChatPlaces();
  }
  function shouldSpeakReply(badge, text, opts) {
    if (opts && opts.speak === false) return false;
    if (opts && opts.speak === true) return true;
    const b = String(badge || "").toUpperCase();
    const t = String(text || "").trim();
    if (!t) return false;
    // Don't speak transient/status prompts.
    if (b === "VOICE" && /^(listening|processing command|microphone)/i.test(t)) return false;
    if (b === "OPENCODE" && /^(thinking\b|processing\b)/i.test(t)) return false;
    if (/^(searching for |connecting to |reconnecting|thinking with )/i.test(t)) return false;
    return true;
  }

  function speakReplyText(badge, text, opts) {
    if (!shouldSpeakReply(badge, text, opts)) return;
    const fn = window.pixiSpeakText;
    if (typeof fn !== "function") return;
    const clean = String(text || "").replace(/\s+/g, " ").trim();
    if (!clean) return;
    try { fn(clean, { force: !!(opts && opts.forceSpeak) }); } catch (e) { console.warn("AR TTS failed:", e); }
  }

  function showReply(badge, text, ms, opts) {
    const msg = String(text == null ? "" : text);
    AR.liveReply = { badge: badge || "PIXI", text: msg };
    AR.replyOpen = true;
    clearTimeout(AR.replyTimer);
    renderChat();
    speakReplyText(badge, msg, opts);
    if (ms !== 0) {
      AR.replyTimer = setTimeout(() => {
        AR.replyOpen = false;
        AR.liveReply = null;
        renderChat();
      }, ms || 11000);
    }
  }
  function hideReply() {
    clearTimeout(AR.replyTimer);
    AR.replyOpen = false;
    AR.liveReply = null;
    renderChat();
  }
  function setVoiceStatus(text, mode) {
    const el = $("#ar-voice-status");
    if (!el) return;
    el.textContent = text;
    el.classList.toggle("rec", mode === "rec");
  }
  function setLocUI() {
    const loc = AR.loc;
    const has = validCoords(loc.lat, loc.lng);
    const latEl = $("#ar-lat"), lngEl = $("#ar-lng"), pip = $("#ar-loc-pip"), st = $("#ar-loc-status");
    if (latEl) latEl.textContent = has ? fmtCoord(loc.lat) : "--.------";
    if (lngEl) lngEl.textContent = has ? fmtCoord(loc.lng) : "--.------";
    if (pip) pip.className = "ar-pip " + (has ? "ok" : "bad");
    if (st) {
      if (has) {
        const src = loc.source || "Device location";
        const acc = loc.accuracy ? ` · ±${Math.round(loc.accuracy)} m` : "";
        st.textContent = `${src}${acc}`;
        const sub = $("#ar-mode-sub");
        if (sub) sub.textContent = `AR HUD · ${src.toUpperCase()}`;
      } else {
        st.textContent = "Location unavailable — connect your phone or allow location access";
      }
    }
    const hwPip = $("#ar-hw-pip");
    if (hwPip) hwPip.className = "ar-pip " + (AR.hardware === "transparent" ? "ar-pip-dim" : "ok");
    const locSub = $("#ar-tool-loc-sub");
    if (locSub) locSub.textContent = has
      ? `${fmtCoord(loc.lat)}, ${fmtCoord(loc.lng)}`
      : "Live location · nearest place search";
  }
  function setHardwareStatus(text) {
    const el = $("#ar-hw-status");
    if (el) el.textContent = text;
  }

  /* ------------------------------------------------------------------ */
  /* location                                                            */
  /* ------------------------------------------------------------------ */
  function applyLocation(lat, lng, accuracy, source) {
    if (!validCoords(lat, lng)) return false;
    const la = Number(lat), ln = Number(lng);
    const key = la.toFixed(3) + "," + ln.toFixed(3);
    const changed = key !== AR.loc.key;
    AR.loc = { lat: la, lng: ln, accuracy: Number(accuracy) || 0, source: source || "Device location", updatedAt: Date.now(), key };
    setLocUI();
    updateMapPosition();
    updateRouteProgress();
    if (changed && AR.resultsQuery) scheduleLocationResearch();
    return true;
  }

  function browserGeolocation(timeout) {
    return new Promise((resolve) => {
      if (!navigator.geolocation) return resolve(null);
      let done = false;
      const finish = (v) => { if (!done) { done = true; resolve(v); } };
      const timer = setTimeout(() => finish(null), (timeout || 6500) + 500);
      try {
        navigator.geolocation.getCurrentPosition(
          (pos) => {
            clearTimeout(timer);
            const c = pos.coords || {};
            finish(validCoords(c.latitude, c.longitude)
              ? { lat: Number(c.latitude), lng: Number(c.longitude), accuracy: Number(c.accuracy) || 0 }
              : null);
          },
          () => { clearTimeout(timer); finish(null); },
          { enableHighAccuracy: true, timeout: timeout || 6500, maximumAge: 60000 }
        );
      } catch { clearTimeout(timer); finish(null); }
    });
  }

  async function resolveInitialLocation() {
    if (AR.loc.updatedAt && Date.now() - AR.loc.updatedAt < 8000) return true;
    setLocUI();
    const browser = await browserGeolocation(5500);
    if (browser) {
      applyLocation(browser.lat, browser.lng, browser.accuracy, "Device GPS");
      return true;
    }
    /* Electron main process geolocation fallback */
    try {
      const d = window.pixiDesktop;
      if (d && typeof d.getLocation === "function") {
        const r = await d.getLocation();
        if (r && validCoords(r.latitude ?? r.lat, r.longitude ?? r.lng)) {
          applyLocation(r.latitude ?? r.lat, r.longitude ?? r.lng, r.accuracy || 0, "Desktop location");
          return true;
        }
      }
    } catch { /* ignore */ }
    /* Coarse IP location from the AR backend */
    try {
      const res = await fetch("/api/ar/location");
      const data = await res.json();
      if (data && data.ok && validCoords(data.lat, data.lng)) {
        const label = data.city ? `Approx. IP location · ${data.city}` : "Approx. IP location";
        applyLocation(data.lat, data.lng, 5000, label);
        return true;
      }
    } catch { /* ignore */ }
    setLocUI();
    return validCoords(AR.loc.lat, AR.loc.lng);
  }
  async function ensureLocation() {
    if (validCoords(AR.loc.lat, AR.loc.lng)) return true;
    return resolveInitialLocation();
  }
  function startGeolocationWatch() {
    if (AR.geoAsked || !navigator.geolocation) return;
    AR.geoAsked = true;
    try {
      AR.geoWatch = navigator.geolocation.watchPosition(
        (pos) => {
          const c = pos.coords || {};
          if (!validCoords(c.latitude, c.longitude)) return;
          /* Don't let a stale desktop GPS ping override live phone sensors. */
          if (AR.mobile.connected && AR.loc.source.startsWith("Phone") && Date.now() - AR.loc.updatedAt < 9000) return;
          applyLocation(c.latitude, c.longitude, c.accuracy, "Device GPS");
        },
        () => { /* initial fallback already handled */ },
        { enableHighAccuracy: true, maximumAge: 4000, timeout: 15000 }
      );
    } catch { /* ignore */ }
  }

  /* ------------------------------------------------------------------ */
  /* heading / compass                                                   */
  /* ------------------------------------------------------------------ */
  function setHeading(deg, source) {
    if (!Number.isFinite(Number(deg))) return;
    AR.heading = norm360(deg);
    AR.headingAt = Date.now();
    AR.headingSource = source || "sensor";
    renderHeading();
    updateArrow();
  }
  function renderHeading() {
    const heading = norm360(AR.heading);
    const needle = $("#ar-compass-needle");
    if (needle) needle.setAttribute("transform", `rotate(${(-heading).toFixed(1)} 100 100)`);
    const dial = $("#ar-compass-dial");
    if (dial) {
      const radius = 84;
      dial.querySelectorAll(".ar-compass-dir").forEach((el) => {
        const deg = Number(el.dataset.deg) || 0;
        const rad = (deg - heading) * Math.PI / 180;
        el.setAttribute("x", (100 + Math.sin(rad) * radius).toFixed(2));
        el.setAttribute("y", (100 - Math.cos(rad) * radius).toFixed(2));
      });
    }
    const headingEl = $("#ar-compass-heading"), pointEl = $("#ar-compass-point");
    if (headingEl) headingEl.textContent = Math.round(heading) + "°";
    if (pointEl) pointEl.textContent = compassPoint(heading);
    const comp = $("#ar-compass");
    if (comp) comp.setAttribute("aria-label", `Compass, heading ${Math.round(heading)} degrees ${compassPoint(heading)}`);
  }
  function onDeviceOrientation(e) {
    /* Live phone heading is preferred while fresh. */
    if (AR.mobile.connected && AR.headingSource === "phone" && Date.now() - AR.headingAt < 6000) return;
    if (typeof e.webkitCompassHeading === "number" && Number.isFinite(e.webkitCompassHeading)) {
      setHeading(e.webkitCompassHeading, "device");
      return;
    }
    /* Only absolute orientation has a true-north alpha; relative alpha drifts. */
    if (e.absolute === true && typeof e.alpha === "number" && Number.isFinite(e.alpha)) {
      setHeading(360 - e.alpha, "device");
    }
  }
  function onDeviceOrientationAbsolute(e) {
    if (AR.mobile.connected && AR.headingSource === "phone" && Date.now() - AR.headingAt < 6000) return;
    if (typeof e.webkitCompassHeading === "number" && Number.isFinite(e.webkitCompassHeading)) {
      setHeading(e.webkitCompassHeading, "device");
      return;
    }
    if (typeof e.alpha === "number" && Number.isFinite(e.alpha)) setHeading(360 - e.alpha, "device");
  }

  /* ------------------------------------------------------------------ */
  /* visual hardware: cameras, phone camera and transparent              */
  /* ------------------------------------------------------------------ */
  const PHONE_SENSORS = "phone-sensors";
  const PHONE_CAMERA = "phone";

  function stopCameraStream() {
    AR.cameraGen++;
    if (AR.cameraStream) {
      try { AR.cameraStream.getTracks().forEach((t) => t.stop()); } catch { /* ignore */ }
      AR.cameraStream = null;
    }
    AR.cameraStreamDeviceId = "";
    const v = $("#ar-camera");
    if (v) { try { v.pause(); } catch { /* ignore */ } v.srcObject = null; v.classList.remove("on"); }
    const sv = $("#ar-smart-camera");
    if (sv) { try { sv.pause(); } catch { /* ignore */ } sv.srcObject = null; sv.classList.remove("on"); }
  }

  function attachCameraStream() {
    for (const sel of ["#ar-camera", "#ar-smart-camera"]) {
      const v = $(sel);
      if (!v) continue;
      if (AR.cameraStream) {
        if (v.srcObject !== AR.cameraStream) v.srcObject = AR.cameraStream;
        try { Promise.resolve(v.play()).catch(() => {}); } catch { /* ignore */ }
      } else {
        try { v.pause(); } catch { /* ignore */ }
        v.srcObject = null;
      }
    }
  }

  function updateCameraViews() {
    const main = $("#ar-camera");
    if (main) main.classList.toggle("on", AR.hardware.startsWith("cam:") && !!AR.cameraStream);
    const smart = $("#ar-smart-camera");
    if (smart) smart.classList.toggle("on", AR.section === "camera" && !!AR.cameraStream);
    const empty = $("#ar-smart-empty");
    if (empty) {
      const show = AR.section === "camera" && !AR.cameraStream;
      empty.classList.toggle("hidden", !show);
      if (show) {
        empty.textContent = AR.cameraError
          ? AR.cameraError
          : (AR.devices.length ? "Opening camera…" : "No camera detected");
      }
    }
  }

  function renderCameraPicker(options) {
    const menu = $("#ar-camera-menu"), value = $("#ar-camera-value");
    if (!menu) return;
    const list = options || Array.from($("#ar-hardware")?.options || []).map((o) => ({
      value: o.value, label: o.textContent, disabled: !!o.disabled,
    }));
    menu.innerHTML = list.map((o) => {
      const active = o.value === AR.hardware;
      return `<button type="button" class="ar-camera-option${active ? " active" : ""}" role="option" aria-selected="${active ? "true" : "false"}" data-value="${esc(o.value)}"${o.disabled ? " disabled" : ""}>${esc(o.label)}</button>`;
    }).join("");
    const selected = list.find((o) => o.value === AR.hardware) || list.find((o) => !o.disabled);
    if (value) value.textContent = selected ? selected.label : "Select visual source";
  }

  function closeCameraPicker() {
    const dock = $("#ar-camera-dock"), trigger = $("#ar-camera-trigger");
    if (dock) dock.classList.remove("open");
    if (trigger) trigger.setAttribute("aria-expanded", "false");
  }

  function rebuildHardwareOptions(desired) {
    const sel = $("#ar-hardware");
    if (!sel) return;
    const options = [];
    if (AR.mobile.code || AR.mobile.paired || AR.mobile.connected) {
      options.push({
        value: PHONE_SENSORS,
        label: AR.mobile.connected ? "Phone sensors (GPS + compass) (connected)" : "Phone sensors (GPS + compass) (pairing…)",
      });
      options.push({
        value: PHONE_CAMERA,
        label: AR.mobile.connected ? "Phone camera + sensors (connected)" : "Phone camera + sensors (pairing…)",
      });
    } else {
      options.push({
        value: PHONE_SENSORS,
        label: "Phone sensors (GPS + compass) — connect phone first",
        disabled: true,
      });
    }
    AR.devices.forEach((d, i) => {
      const label = d.label ? shortText(d.label, 42) : `Camera ${i + 1}`;
      options.push({ value: "cam:" + d.deviceId, label });
    });
    if (!AR.devices.length) options.push({ value: "__none", label: "No camera detected", disabled: true });
    options.push({ value: "transparent", label: "Completely transparent (smart glasses)" });

    const want = desired || AR.hardware;
    const exists = options.some((o) => o.value === want && !o.disabled);
    const fallback = AR.mobile.connected ? PHONE_SENSORS : "transparent";
    sel.innerHTML = options.map((o) =>
      `<option value="${esc(o.value)}"${o.disabled ? " disabled" : ""}>${esc(o.label)}</option>`
    ).join("");
    if (exists) sel.value = want;
    else { sel.value = fallback; AR.hardware = fallback; }
    renderCameraPicker(options);
  }

  function rebuildSmartCameraOptions() {
    const sel = $("#ar-smart-camera-select");
    if (!AR.smartCameraDeviceId || !AR.devices.some((d) => d.deviceId === AR.smartCameraDeviceId)) {
      AR.smartCameraDeviceId = AR.devices.length ? AR.devices[0].deviceId : "";
    }
    if (!sel) return;
    if (!AR.devices.length) {
      sel.innerHTML = '<option value="" disabled>No camera detected</option>';
      sel.disabled = true;
      return;
    }
    sel.disabled = false;
    sel.innerHTML = AR.devices.map((d, i) => {
      const label = d.label ? shortText(d.label, 42) : `Camera ${i + 1}`;
      return `<option value="${esc(d.deviceId)}">${esc(label)}</option>`;
    }).join("");
    sel.value = AR.smartCameraDeviceId;
  }

  async function refreshDevices(forcePick) {
    try {
      if (navigator.mediaDevices && typeof navigator.mediaDevices.enumerateDevices === "function") {
        const all = await navigator.mediaDevices.enumerateDevices();
        AR.devices = (all || []).filter((d) => d.kind === "videoinput" && d.deviceId);
      }
    } catch { AR.devices = []; }
    if (!AR.hardwareTouched && (AR.hardwareFirstPick || forcePick)) {
      /* The main AR backdrop stays completely transparent by default. Cameras
         are only opened when explicitly chosen (or for the smart-box view). */
      if (AR.mobile.connected) AR.hardware = PHONE_SENSORS;
      else AR.hardware = "transparent";
      AR.hardwareFirstPick = false;
    }
    rebuildHardwareOptions();
    rebuildSmartCameraOptions();
    if (!AR.applying) await applyHardwareSource();
  }

  function setElectronTransparency(on) {
    try {
      const d = window.pixiDesktop;
      if (d && typeof d.setOverlayBackground === "function") {
        const r = d.setOverlayBackground(!!on);
        if (r && typeof r.catch === "function") r.catch(() => {});
      }
    } catch { /* best effort */ }
  }

  function setTransparentBackdrop(on) {
    document.documentElement.classList.toggle("ar-transparent", !!on);
    document.body.classList.toggle("ar-transparent", !!on);
    setElectronTransparency(!!on);
  }

  async function openCameraStream(deviceId) {
    if (!deviceId) return false;
    if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function") {
      throw new Error("Camera API is not available");
    }
    if (AR.cameraStream && AR.cameraStreamDeviceId === deviceId) {
      attachCameraStream();
      return true;
    }
    // Release the previous stream BEFORE opening a new one. On Windows,
    // requesting a second stream while the old one still holds the device
    // makes MediaFoundation fail to reserve capture buffers repeatedly.
    stopCameraStream();
    const gen = ++AR.cameraGen;
    const constraints = {
      audio: false,
      video: {
        deviceId: { exact: deviceId },
        width: { ideal: 1280 }, height: { ideal: 720 },
        frameRate: { ideal: 30, max: 30 },
      },
    };
    const stream = await navigator.mediaDevices.getUserMedia(constraints);
    if (gen !== AR.cameraGen || !AR.active) {
      try { stream.getTracks().forEach((t) => t.stop()); } catch { /* ignore */ }
      return false;
    }
    AR.cameraStream = stream;
    AR.cameraStreamDeviceId = deviceId;
    AR.cameraError = "";
    attachCameraStream();
    return true;
  }

  async function syncCameraForMode() {
    const mode = AR.hardware;
    const wantMain = mode.startsWith("cam:");
    const wantSmart = AR.section === "camera";
    const wantId = wantMain ? mode.slice(4) : (wantSmart ? AR.smartCameraDeviceId : "");
    if (!wantId) {
      AR.cameraError = "";
      stopCameraStream();
      updateCameraViews();
      return false;
    }
    try {
      const ok = await openCameraStream(wantId);
      AR.cameraError = ok ? "" : "Camera unavailable";
      updateCameraViews();
      return ok;
    } catch (err) {
      AR.cameraError = (err && err.message) ? shortText(err.message, 60) : "Camera unavailable";
      stopCameraStream();
      updateCameraViews();
      return false;
    }
  }

  async function applyHardwareSource() {
    if (AR.applying) return;
    AR.applying = true;
    try {
      const sel = $("#ar-hardware");
      if (sel && sel.value !== AR.hardware && Array.from(sel.options).some((o) => o.value === AR.hardware)) {
        sel.value = AR.hardware;
        renderCameraPicker();
      }
      const mode = AR.hardware;
      const mobileFrame = $("#ar-mobile-frame");
      if (mode === "transparent" || mode === PHONE_SENSORS) {
        if (mobileFrame) mobileFrame.classList.remove("on");
        setTransparentBackdrop(true);
        setHardwareStatus(mode === "transparent"
          ? "Visual hardware: completely transparent (see-through)"
          : "Visual hardware: phone sensors (GPS + compass)");
      } else {
        setTransparentBackdrop(false);
        if (mode === PHONE_CAMERA) {
          const fresh = AR.mobile.frameAt && Date.now() - AR.mobile.frameAt < 9000;
          if (mobileFrame) {
            mobileFrame.classList.toggle("on", !!fresh);
            if (fresh) mobileFrame.classList.add("rear");
          }
          setHardwareStatus(fresh ? "Visual hardware: phone camera + sensors" : "Visual hardware: phone camera (waiting for frames)");
        } else {
          if (mobileFrame) mobileFrame.classList.remove("on");
          if (mode.startsWith("cam:")) {
            const dev = AR.devices.find((d) => d.deviceId === mode.slice(4));
            setHardwareStatus("Visual hardware: " + shortText((dev && dev.label) || "camera", 36));
          }
        }
      }
      const ok = await syncCameraForMode();
      if (mode.startsWith("cam:") && !ok) {
        const msg = AR.cameraError || "permission denied";
        /* Fall back to transparent rather than leaving a dead black source. */
        AR.hardware = "transparent";
        AR.hardwareTouched = true;
        rebuildHardwareOptions("transparent");
        setTransparentBackdrop(true);
        stopCameraStream();
        updateCameraViews();
        setHardwareStatus("Camera unavailable — using transparent background");
        showReply("VISUAL", "Could not open that camera (" + msg + "). Switched to the completely transparent background.", 8000);
      } else if (mode.startsWith("cam:")) {
        const dev2 = AR.devices.find((d) => d.deviceId === mode.slice(4));
        setHardwareStatus("Visual hardware: " + shortText((dev2 && dev2.label) || "camera", 36));
      }
    } finally {
      AR.applying = false;
    }
  }

  async function selectHardware(value, touched) {
    if (touched !== false) AR.hardwareTouched = true;
    AR.hardware = value;
    if (value.startsWith("cam:")) {
      AR.smartCameraDeviceId = value.slice(4);
      rebuildSmartCameraOptions();
    }
    const sel = $("#ar-hardware");
    if (sel) sel.value = value;
    renderCameraPicker();
    await applyHardwareSource();
  }

  async function selectSmartCamera(deviceId) {
    if (!deviceId) return;
    AR.smartCameraDeviceId = deviceId;
    const sel = $("#ar-smart-camera-select");
    if (sel) sel.value = deviceId;
    if (AR.hardware.startsWith("cam:")) {
      AR.hardwareTouched = true;
      AR.hardware = "cam:" + deviceId;
      rebuildHardwareOptions();
    }
    await applyHardwareSource();
  }

  /* ------------------------------------------------------------------ */
  /* Leaflet map                                                         */
  /* ------------------------------------------------------------------ */
  function mapPinClass(kind) { return kind === "you" ? "ar-map-pin you" : kind === "dest" ? "ar-map-pin dest" : "ar-map-pin"; }
  function mapIcon(kind) {
    return window.L.divIcon({
      className: "",
      html: `<div class="${mapPinClass(kind)}"></div>`,
      iconSize: [24, 24],
      iconAnchor: kind === "result" ? [12, 24] : [12, 12],
    });
  }

  function initMap() {
    if (AR.mapReady || !window.L) return AR.mapReady;
    const el = $("#ar-map");
    if (!el || !el.clientWidth || !el.clientHeight) return false;
    try {
      const center = validCoords(AR.loc.lat, AR.loc.lng) ? [AR.loc.lat, AR.loc.lng] : [25.2854, 51.531];
      const map = window.L.map(el, {
        zoomControl: true,
        attributionControl: true,
        preferCanvas: true,
        worldCopyJump: true,
      });
      AR.map = map;
      map.setView(center, MAP_ZOOM);
      AR.mapTile = window.L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
      });
      AR.mapTile.addTo(AR.map);
      AR.map.on("dragstart", () => { AR.mapUserMoved = true; AR.autoFitResults = false; });
      const mapHeader = document.querySelector("#ar-map-card header span");
      AR.mapTile.on("tileerror", () => { if (mapHeader) mapHeader.textContent = "NEARBY MAP · TILES OFFLINE"; });
      AR.mapTile.on("tileload", () => { if (mapHeader) mapHeader.textContent = "NEARBY MAP"; });
      if (window.ResizeObserver && !AR.mapRO) {
        AR.mapRO = new ResizeObserver(() => { try { AR.map?.invalidateSize(); } catch { /* ignore */ } });
        if (el) AR.mapRO.observe(el);
      }
      AR.mapReady = true;
      setTimeout(() => { try { AR.map?.invalidateSize(); } catch { /* ignore */ } }, 60);
      updateMapPosition(true);
      drawRouteOnMap();
      drawSearchMarkers();
    } catch (err) {
      console.warn("AR map init failed:", err);
      try { if (AR.map && !AR.mapReady) AR.map.remove(); } catch { /* ignore */ }
      AR.map = null;
      AR.mapTile = null;
      AR.mapReady = false;
    }
    return AR.mapReady;
  }

  function updateMapPosition(recenter) {
    if (!AR.mapReady || !AR.map) return;
    if (!validCoords(AR.loc.lat, AR.loc.lng)) return;
    const ll = [AR.loc.lat, AR.loc.lng];
    try {
      if (!AR.youMarker) AR.youMarker = window.L.marker(ll, { icon: mapIcon("you"), interactive: false, zIndexOffset: 600 }).addTo(AR.map);
      else AR.youMarker.setLatLng(ll);
      if (!AR.route && AR.focusedResult >= 0) {
        const focused = AR.results[AR.focusedResult];
        if (focused && focused.location && validCoords(focused.location.lat, focused.location.lng)) {
          if (recenter || !AR.mapUserMoved) {
            const fl = [Number(focused.location.lat), Number(focused.location.lng)];
            AR.map.setView(fl, Math.max(AR.map.getZoom() || MAP_ZOOM, MAP_ZOOM), { animate: false });
          }
          return;
        }
      }
      if (!AR.route && AR.autoFitResults && AR.results.length) {
        fitSearchResults();
        return;
      }
      if (recenter || (!AR.route && !AR.mapUserMoved)) {
        const zoom = Math.max(AR.map.getZoom() || MAP_ZOOM, MAP_ZOOM);
        AR.map.setView(ll, zoom, { animate: false });
      }
    } catch { /* ignore */ }
  }

  function drawSearchMarkers() {
    if (!AR.mapReady || !AR.map) return;
    try {
      if (AR.searchLayer) { AR.map.removeLayer(AR.searchLayer); AR.searchLayer = null; }
      AR.resultMarkers = [];
      if (AR.route || !AR.results.length) { renderChatPlaces(); return; }
      const group = window.L.layerGroup();
      AR.results.slice(0, 10).forEach((p, i) => {
        if (!p.location) return;
        const marker = window.L.marker([p.location.lat, p.location.lng], { icon: mapIcon("result") });
        marker.bindTooltip(esc(p.name), { direction: "top", offset: [0, -18], opacity: 0.9 });
        marker.on("click", () => navigateToPlace(p));
        AR.resultMarkers[i] = marker;
        group.addLayer(marker);
      });
      AR.searchLayer = group.addTo(AR.map);
      applyResultFocusUI();
      renderChatPlaces();
    } catch { /* ignore */ }
  }

  function drawRouteOnMap() {
    if (!AR.mapReady || !AR.map) return;
    try {
      if (AR.routeLayer) { AR.map.removeLayer(AR.routeLayer); AR.routeLayer = null; }
      if (AR.destMarker) { AR.map.removeLayer(AR.destMarker); AR.destMarker = null; }
      if (AR.searchLayer) { AR.map.removeLayer(AR.searchLayer); AR.searchLayer = null; }
      if (!AR.route || !AR.route.points || !AR.route.points.length) {
        drawSearchMarkers();
        return;
      }
      const latlngs = AR.route.points.map((p) => [p.lat, p.lng]);
      const group = window.L.layerGroup();
      window.L.polyline(latlngs, { color: "#22d3ee", weight: 11, opacity: 0.18, lineJoin: "round", lineCap: "round" }).addTo(group);
      window.L.polyline(latlngs, { color: "#67e8f9", weight: 4.5, opacity: 0.92, lineJoin: "round", lineCap: "round", dashArray: "1 8" }).addTo(group);
      AR.routeLayer = group.addTo(AR.map);
      const dest = AR.route.dest;
      AR.destMarker = window.L.marker([dest.lat, dest.lng], { icon: mapIcon("dest") }).addTo(AR.map);
      AR.destMarker.bindTooltip(esc(AR.route.name || "Destination"), { direction: "top", offset: [0, -14] });
      const bounds = window.L.latLngBounds(latlngs);
      if (validCoords(AR.loc.lat, AR.loc.lng)) bounds.extend([AR.loc.lat, AR.loc.lng]);
      AR.map.fitBounds(bounds, { padding: [28, 28], maxZoom: MAP_ZOOM, animate: false });
      AR.mapUserMoved = false;
    } catch (err) { console.warn("AR route draw failed:", err); }
  }

  function boxMode() {
    const card = $("#ar-map-card");
    if (card && card.classList.contains("has-visual")) return "visual";
    if (card && card.classList.contains("has-app")) return "app";
    return "map";
  }

  function hideVisual() {
    const card = $("#ar-map-card");
    const host = $("#ar-visual-host");
    if (host) host.classList.add("hidden");
    if (card) card.classList.remove("has-visual");
    document.body.classList.remove("ar-visual-open");
    if (AR.boxMode === "visual") AR.boxMode = "map";
  }

  function clearVisual() {
    hideVisual();
    const frame = $("#ar-visual-frame");
    if (frame) frame.removeAttribute("srcdoc");
    AR.visual = null;
    const title = $("#ar-visual-title");
    if (title) title.textContent = "Visual";
  }

  function showVisual(item) {
    if (!item || !item.html) return false;
    const card = $("#ar-map-card");
    const frame = $("#ar-visual-frame");
    const host = $("#ar-visual-host");
    if (!card || !frame || !host) return false;
    if (card.classList.contains("has-app") && typeof window.closeWorldApp === "function") {
      Promise.resolve(window.closeWorldApp()).catch(() => {});
      card.classList.remove("has-app");
    }
    const id = String(item.id || item.item_id || "");
    const html = String(item.html || "");
    const prompt = String(item.prompt || "");
    const same = !!(AR.visual && AR.visual.id === id && AR.visual.html === html);
    AR.visual = { id, prompt, html };
    if (!same) frame.srcdoc = html;
    const titleEl = $("#ar-visual-title");
    if (titleEl) titleEl.textContent = shortText(prompt || "Visual", 46);
    host.classList.remove("hidden");
    card.classList.remove("hidden");
    card.classList.add("has-visual");
    const region = $("#ar-map-region");
    if (region) region.classList.remove("nav-dest");
    document.body.classList.add("ar-visual-open");
    if (AR.dockOpen) closeAppDock();
    AR.boxMode = "visual";
    AR.mapVisible = true;
    return true;
  }

  function showMap(show) {
    const card = $("#ar-map-card");
    const circle = $("#ar-map-circle");
    if (show !== false) hideVisual();
    AR.mapVisible = true;
    if (circle) circle.classList.remove("hidden");
    if (card) card.classList.toggle("hidden", show === false);
    const refresh = () => {
      initMap();
      if (AR.mapReady && AR.map) {
        try { AR.map.invalidateSize(); } catch { /* ignore */ }
        updateMapPosition(true);
        drawRouteOnMap();
        drawSearchMarkers();
      }
    };
    refresh();
    requestAnimationFrame(refresh);
    [120, 420, 900].forEach((ms) => setTimeout(() => {
      if (!AR.mapVisible) return;
      refresh();
    }, ms));
  }
  function toggleMap() { showMap(true); }

  /* ------------------------------------------------------------------ */
  /* destination entry when Navigation is open without a route           */
  /* ------------------------------------------------------------------ */
  function resetDestSearch(clearInput) {
    clearTimeout(AR.destTimer);
    AR.destSeq++;
    AR.destResults = [];
    const results = $("#ar-dest-results"), hint = $("#ar-dest-hint"), input = $("#ar-dest-input");
    if (results) { results.classList.remove("show"); results.innerHTML = ""; }
    if (hint) {
      hint.classList.remove("hidden");
      hint.textContent = "Type a place or address to see nearby suggestions.";
    }
    if (clearInput && input) input.value = "";
  }

  function renderDestResults(list, loading, message) {
    const results = $("#ar-dest-results"), hint = $("#ar-dest-hint");
    if (!results) return;
    if (loading) {
      results.classList.remove("show");
      results.innerHTML = "";
      if (hint) {
        hint.classList.remove("hidden");
        hint.textContent = "Searching nearby places…";
      }
      return;
    }
    if (!list || !list.length) {
      results.innerHTML = `<div class="ar-empty">${esc(message || "No nearby destinations matched.")}</div>`;
      results.classList.add("show");
      if (hint) hint.classList.add("hidden");
      return;
    }
    results.innerHTML = list.map((p, i) => {
      const addr = p.address ? esc(shortText(p.address, 74)) : "Nearby place";
      const dist = p.distanceText ? esc(p.distanceText) : (typeof p.distanceMeters === "number" ? esc(formatDist(p.distanceMeters)) : "");
      const dir = (typeof p.bearing === "number") ? `${esc(compassPoint(p.bearing))} · ${Math.round(p.bearing)}°` : "";
      return `<button type="button" class="ar-result ar-dest-result" role="option" data-idx="${i}" title="Navigate to ${esc(p.name)}">
        <span class="ar-result-pin"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M12 21s7-5.6 7-11a7 7 0 1 0-14 0c0 5.4 7 11 7 11Z"/><circle cx="12" cy="10" r="2.5"/></svg></span>
        <span class="ar-result-main"><span class="ar-result-name">${esc(p.name)}</span><span class="ar-result-addr">${addr}</span></span>
        <span class="ar-result-right"><b class="ar-result-dist">${dist}</b><span class="ar-result-bearing">${dir}</span></span>
        <span class="ar-result-go">GO</span>
      </button>`;
    }).join("");
    results.classList.add("show");
    if (hint) hint.classList.add("hidden");
    results.querySelectorAll(".ar-dest-result").forEach((btn) => {
      btn.onclick = () => {
        const p = AR.destResults[Number(btn.dataset.idx)];
        if (p) chooseDestination(p);
      };
    });
  }

  async function searchDestinations(q, seq) {
    const query = String(q || "").trim();
    if (query.length < 2) return;
    const params = new URLSearchParams({ q: query });
    if (validCoords(AR.loc.lat, AR.loc.lng)) {
      params.set("lat", String(AR.loc.lat));
      params.set("lng", String(AR.loc.lng));
    }
    try {
      const res = await fetch(`/api/ar/places?${params.toString()}`);
      const data = await res.json();
      if (seq !== AR.destSeq) return;
      const list = Array.isArray(data) ? data : [];
      AR.destResults = list;
      renderDestResults(list, false, `No nearby destinations matched “${query}”.`);
    } catch (err) {
      if (seq !== AR.destSeq) return;
      AR.destResults = [];
      renderDestResults([], false, "Destination search failed: " + ((err && err.message) || "network error"));
    }
  }

  async function chooseDestination(place) {
    if (!place) return;
    resetDestSearch(true);
    await navigateToPlace(place);
  }

  /* ------------------------------------------------------------------ */
  /* place search (nearest match from the connected device location)     */
  /* ------------------------------------------------------------------ */
  function setActiveChip(q) {
    const low = String(q || "").trim().toLowerCase();
    document.querySelectorAll("#ar-chips button").forEach((b) => {
      b.classList.toggle("active", b.dataset.q.toLowerCase() === low);
    });
  }

  function renderResults(list, loading, message) {
    const box = $("#ar-results");
    if (!box) return;
    const region = $("#ar-map-region");
    if (region) region.classList.toggle("has-results", !!loading || !!(list && list.length));
    if (loading) {
      box.innerHTML = '<div class="ar-empty">Finding the closest matches to your device location…</div>';
      return;
    }
    if (!list || !list.length) {
      box.innerHTML = `<div class="ar-empty">${esc(message || "No matching places found nearby. Try a broader search or another category.")}</div>`;
      return;
    }
    box.innerHTML = list.map((p, i) => {
      const addr = p.address ? esc(shortText(p.address, 74)) : "Nearby place";
      const dist = p.distanceText ? esc(p.distanceText) : (typeof p.distanceMeters === "number" ? esc(formatDist(p.distanceMeters)) : "");
      const dir = (typeof p.bearing === "number") ? `${esc(compassPoint(p.bearing))} · ${Math.round(p.bearing)}°` : "";
      return `<button type="button" class="ar-result" data-idx="${i}" title="Navigate to ${esc(p.name)}">
        <span class="ar-result-pin"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M12 21s7-5.6 7-11a7 7 0 1 0-14 0c0 5.4 7 11 7 11Z"/><circle cx="12" cy="10" r="2.5"/></svg></span>
        <span class="ar-result-main"><span class="ar-result-name">${esc(p.name)}</span><span class="ar-result-addr">${addr}</span></span>
        <span class="ar-result-right"><b class="ar-result-dist">${dist}</b><span class="ar-result-bearing">${dir}</span></span>
        <span class="ar-result-go">GO</span>
      </button>`;
    }).join("");
    box.querySelectorAll(".ar-result").forEach((btn) => {
      btn.onclick = () => {
        const p = AR.results[Number(btn.dataset.idx)];
        if (p) navigateToPlace(p);
      };
    });
  }

  async function fetchPlaces(q, opts) {
    opts = opts || {};
    const query = String(q || "").trim();
    if (query.length < 2) return [];
    if (!(await ensureLocation())) {
      renderResults([], false, "I need your device location first. Connect your phone or allow location access, then try again.");
      return [];
    }
    if (opts.render !== false) {
      AR.resultsQuery = query;
      setActiveChip(query);
      const inp = $("#ar-search-input");
      if (inp && inp.value !== query) inp.value = query;
      renderResults([], true);
    }
    const seq = ++AR.resultsSeq;
    const params = new URLSearchParams({ q: query, lat: String(AR.loc.lat), lng: String(AR.loc.lng) });
    try {
      const res = await fetch(`/api/ar/places?${params.toString()}`);
      const data = await res.json();
      if (seq !== AR.resultsSeq) return []; /* a newer search superseded this one */
      const list = Array.isArray(data) ? data : [];
      AR.results = list;
      AR.focusedResult = -1;
      AR.autoFitResults = !!list.length;
      AR.mapUserMoved = false;
      AR.resultsAt = Date.now();
      if (opts.render !== false) {
        AR.resultsQuery = query;
        renderResults(list, false, `No places matched “${query}” near you.`);
        if (!AR.mapVisible) showMap(true);
        drawSearchMarkers();
        fitSearchResults();
      } else {
        renderChatPlaces();
      }
      return list;
    } catch (err) {
      if (opts.render !== false) renderResults([], false, "Place search failed: " + ((err && err.message) || "network error"));
      return [];
    }
  }

  function scheduleLocationResearch() {
    clearTimeout(AR.resTimer);
    AR.resTimer = setTimeout(() => {
      if (!AR.resultsQuery || AR.busy) return;
      if (Date.now() - AR.resultsAt < 1800) return;
      fetchPlaces(AR.resultsQuery, { render: true });
    }, 900);
  }

  /* ------------------------------------------------------------------ */
  /* routing + arrow HUD                                                 */
  /* ------------------------------------------------------------------ */
  async function fetchDirections(place) {
    if (!(await ensureLocation())) return { ok: false, error: "No device location available." };
    const params = new URLSearchParams({
      origin: `${AR.loc.lat},${AR.loc.lng}`,
      destination: `${place.location.lat},${place.location.lng}`,
      dest_name: place.name || "Destination",
    });
    try {
      const res = await fetch(`/api/ar/directions?${params.toString()}`);
      return await res.json();
    } catch (err) {
      return { ok: false, error: (err && err.message) || "Routing request failed" };
    }
  }

  function routeTarget() {
    if (!AR.route) return null;
    const steps = AR.route.steps || [];
    if (validCoords(AR.loc.lat, AR.loc.lng) && AR.route.dest && haversine(AR.loc, AR.route.dest) < 24) return AR.route.dest;
    if (!steps.length) return AR.route.dest;
    const i = Math.min(AR.routeStepIdx || 0, steps.length - 1);
    const cur = steps[i];
    const next = steps[i + 1];
    if (cur && validCoords(AR.loc.lat, AR.loc.lng) && next) {
      if (haversine(AR.loc, cur.location) < 18) return next.location;
    }
    return (cur && cur.location) || AR.route.dest;
  }

  function relativeTurnCue(rel) {
    const r = norm360(rel);
    if (r < 22.5 || r >= 337.5) return "Straight ahead";
    if (r < 67.5) return "Bear right";
    if (r < 112.5) return "Turn right";
    if (r < 157.5) return "Sharp right";
    if (r < 202.5) return "Turn around";
    if (r < 247.5) return "Sharp left";
    if (r < 292.5) return "Turn left";
    return "Bear left";
  }

  function updateArrow() {
    const wrap = $("#ar-arrow-wrap"), arrow = $("#ar-arrow"), guide = $("#ar-guidance");
    const cue = $("#ar-nav-cue"), cueArrows = $("#ar-nav-cue-arrows");
    const cueDist = $("#ar-nav-cue-dist"), cueText = $("#ar-nav-cue-text");
    const setVisible = (mapArrow, centerCue) => {
      if (wrap) wrap.classList.toggle("on", !!mapArrow);
      if (cue) cue.classList.toggle("on", !!centerCue);
      if (!mapArrow && !centerCue) {
        if (guide) guide.textContent = "";
        if (cueDist) cueDist.textContent = "--";
        if (cueText) cueText.textContent = "--";
        AR.arrowAngle = null;
      }
    };
    if (!wrap || !arrow) return;
    const target = routeTarget();
    const arrived = !!(AR.route && AR.route.arrived);
    if (!target || arrived) {
      setVisible(false, false);
      return;
    }
    const here = validCoords(AR.loc.lat, AR.loc.lng) ? AR.loc : (AR.route && AR.route.origin) || null;
    if (!here) {
      setVisible(false, false);
      return;
    }
    const br = bearing(here, target);
    const rel = norm360(br - (AR.heading || 0));
    arrow.style.transform = `rotate(${rel.toFixed(1)}deg)`;
    if (cueArrows) {
      /* Accumulate the shortest rotation so 359 -> 1 turns 2 degrees, not 358. */
      const prev = Number.isFinite(AR.arrowAngle) ? AR.arrowAngle : rel;
      const delta = ((rel - norm360(prev) + 540) % 360) - 180;
      AR.arrowAngle = prev + delta;
      cueArrows.style.transform = `rotate(${AR.arrowAngle.toFixed(1)}deg)`;
    }
    const centerCue = !!(AR.active && AR.route && (AR.section || "camera") === "navigation");
    setVisible(true, centerCue);
    const steps = AR.route.steps || [];
    const cur = steps[Math.min(AR.routeStepIdx || 0, steps.length - 1)];
    if (guide) {
      if (cur && cur.instruction) guide.textContent = shortText(cur.instruction, 72) + " \u00b7 " + compassPoint(br);
      else guide.textContent = "Continue toward " + (AR.route.name || "destination");
    }
    if (cueDist) cueDist.textContent = formatDist(haversine(here, target));
    if (cueText) cueText.textContent = relativeTurnCue(rel) + " \u00b7 " + compassPoint(br);
  }

  function formatEtaClock(ms) {
    try {
      return new Date(Date.now() + ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    } catch { return "--:--"; }
  }

  function renderRoute() {
    const route = AR.route;
    const card = $("#ar-route-card");
    const routeSub = $("#ar-tool-route-sub");
    const distEl = $("#ar-route-dist"), etaEl = $("#ar-route-eta"), durEl = $("#ar-route-duration");
    const statusEl = $("#ar-route-status"), statusDot = $("#ar-route-status-dot");
    const nameEl = $("#ar-route-name"), metaEl = $("#ar-route-meta");
    const stepEl = $("#ar-route-step"), nextEl = $("#ar-route-next");
    if (!route || !card) {
      if (card) card.classList.add("hidden");
      if (routeSub) routeSub.textContent = "No active route";
      if (distEl) distEl.textContent = "—";
      if (etaEl) etaEl.textContent = "—";
      if (durEl) durEl.textContent = "—";
      if (statusEl) statusEl.textContent = "Idle";
      if (statusDot) statusDot.className = "ar-route-dot";
      updateArrow();
      return;
    }
    card.classList.remove("hidden");
    if (routeSub) routeSub.textContent = `${route.name || "Destination"} · ${formatDist(route.distanceMeters)}`;
    const steps = route.steps || [];
    const idx = Math.min(AR.routeStepIdx || 0, Math.max(0, steps.length - 1));
    const cur = steps[idx] || null;
    const next = steps[idx + 1] || null;
    const mins = Math.max(1, Math.round((Number(route.durationSeconds) || 0) / 60));
    const secs = Math.max(1, Number(route.durationSeconds) || mins * 60);
    if (distEl) distEl.textContent = formatDist(route.distanceMeters);
    if (etaEl) etaEl.textContent = formatEtaClock(secs * 1000);
    if (durEl) durEl.textContent = `${mins} min`;
    if (statusEl) statusEl.textContent = route.arrived ? "Arrived" : "En route";
    if (statusDot) statusDot.className = "ar-route-dot " + (route.arrived ? "done" : "on");
    if (nameEl) nameEl.textContent = route.name || "Destination";
    if (metaEl) metaEl.textContent = `${formatDist(route.distanceMeters)} · ${mins} min by bike`;
    if (stepEl) {
      if (cur) {
        const d = validCoords(AR.loc.lat, AR.loc.lng) ? haversine(AR.loc, cur.location) : null;
        stepEl.textContent = (d != null ? `In ${formatDist(d)}: ` : "") + cur.instruction;
      } else stepEl.textContent = "Follow the route to your destination.";
    }
    if (nextEl) {
      if (next) nextEl.textContent = `Then: ${next.instruction} (${formatDist(next.distanceMeters || haversine(cur.location, next.location))})`;
      else {
        const d = validCoords(AR.loc.lat, AR.loc.lng) ? haversine(AR.loc, route.dest) : null;
        nextEl.textContent = d != null ? `Destination is ${formatDist(d)} away.` : "Then arrive at your destination.";
      }
    }
    updateArrow();
  }

  function updateRouteProgress() {
    if (!AR.route || !validCoords(AR.loc.lat, AR.loc.lng)) { renderHeading(); return; }
    const steps = AR.route.steps || [];
    if (steps.length) {
      let best = 0, bestD = Infinity;
      for (let i = 0; i < steps.length; i++) {
        const s = steps[i];
        if (!s.location) continue;
        const d = haversine(AR.loc, s.location);
        /* Prefer the nearest step, with a slight bias to forward progress. */
        const score = d + Math.abs(i - (AR.routeStepIdx || 0)) * 0.5;
        if (score < bestD) { bestD = score; best = i; }
      }
      AR.routeStepIdx = best;
    }
    const destD = AR.route.dest ? haversine(AR.loc, AR.route.dest) : Infinity;
    if (destD < 24 && !AR.route.arrived) {
      AR.route.arrived = true;
      showReply("ARRIVED", `You have reached ${AR.route.name || "your destination"}.`, 9000);
      const g = $("#ar-guidance");
      if (g) g.textContent = `Arrived at ${shortText(AR.route.name || "destination", 44)}`;
    }
    renderRoute();
    renderHeading();
  }

  function setRoute(data, place) {
    AR.route = {
      name: data.destinationName || place.name || "Destination",
      dest: data.destination || { lat: place.location.lat, lng: place.location.lng },
      origin: validCoords(AR.loc.lat, AR.loc.lng) ? { lat: AR.loc.lat, lng: AR.loc.lng } : null,
      points: Array.isArray(data.points) ? data.points : [],
      steps: Array.isArray(data.steps) ? data.steps : [],
      distanceMeters: Number(data.distanceMeters) || 0,
      durationSeconds: Number(data.durationSeconds) || 0,
      arrived: false,
    };
    AR.routeStepIdx = 0;
    updateRouteProgress();
    renderRoute();
    showTool("navigation");
    showMap(true);
    drawRouteOnMap();
  }

  function endRoute(quiet) {
    AR.route = null;
    AR.routeStepIdx = 0;
    renderRoute();
    drawRouteOnMap();
    updateMapPosition(true);
    updateArrow();
    renderSectionUI();
    if (!quiet) showReply("PIXI", "Navigation ended.", 3200);
  }

  async function navigateToPlace(place) {
    if (!place || !place.location) return;
    if (!(await ensureLocation())) {
      showReply("PIXI", "I need your device location before I can navigate.");
      return;
    }
    if ($("#ar-map-card")?.classList.contains("has-app") && typeof window.closeWorldApp === "function") {
      try { await window.closeWorldApp(); } catch { /* ignore */ }
    }
    showReply("ROUTING", `Finding the best bike route to ${place.name}…`, 6000);
    const data = await fetchDirections(place);
    if (!data || !data.ok) {
      showReply("PIXI", (data && data.error) || "Could not calculate a route.");
      return;
    }
    setRoute(data, place);
    const mins = Math.max(1, Math.round((Number(data.durationSeconds) || 0) / 60));
    showReply("ROUTE", `${place.name} · ${formatDist(data.distanceMeters)} · about ${mins} min by bike. Follow the arrow.`, 8000);
  }

  /* ------------------------------------------------------------------ */
  /* same OpenCode command brain as the main app                         */
  /* ------------------------------------------------------------------ */
  function badgeFor(data) {
    const eng = String((data && data.engine) || "");
    if (eng.toLowerCase().includes("opencode")) return "OPENCODE";
    if (data && data.action === "pc") return "PC CONTROL";
    return "PIXI";
  }

  function ensureSessionId() {
    if (AR.sessionId) return AR.sessionId;
    let stored = "";
    try { stored = sessionStorage.getItem("pixi_ar_session") || ""; } catch { /* ignore */ }
    if (!stored) stored = "ar-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 10);
    AR.sessionId = stored;
    try { sessionStorage.setItem("pixi_ar_session", stored); } catch { /* ignore */ }
    return AR.sessionId;
  }

  function arContextPayload() {
    const places = (AR.results || []).slice(0, 10).map((p) => ({
      name: String((p && p.name) || ""),
      address: String((p && p.address) || ""),
      distanceText: String((p && p.distanceText) || ""),
      location: p && p.location && validCoords(p.location.lat, p.location.lng)
        ? { lat: Number(p.location.lat), lng: Number(p.location.lng) } : null,
    })).filter((p) => p.name && p.location);
    const route = AR.route ? {
      name: AR.route.name || "",
      distanceMeters: Number(AR.route.distanceMeters) || 0,
      durationSeconds: Number(AR.route.durationSeconds) || 0,
      dest: AR.route.dest || null,
    } : null;
    return {
      places,
      query: AR.resultsQuery || "",
      route,
      active_tool: AR.tool || "menu",
      box_mode: boxMode(),
      visual: AR.visual ? { id: AR.visual.id || "", prompt: AR.visual.prompt || "" } : null,
    };
  }

  function arHistorySnapshot() {
    return (AR.history || []).slice(-12).map((h) => ({
      role: h.role,
      text: String(h.text || "").slice(0, 2000),
      action: h.action,
      query: h.query,
      badge: h.badge,
    }));
  }

  function arBrainPayload() {
    return {
      session_id: ensureSessionId(),
      history: arHistorySnapshot(),
      context: arContextPayload(),
    };
  }

  function pushArHistory(role, text, meta) {
    const clean = String(text || "").replace(/\r\n?/g, "\n").replace(/[ \t]+\n/g, "\n").replace(/\n{3,}/g, "\n\n").trim();
    if (!clean) return;
    const entry = { role: role === "assistant" ? "assistant" : "user", text: clean };
    if (meta && meta.action) entry.action = String(meta.action);
    if (meta && meta.query) entry.query = String(meta.query).slice(0, 200);
    if (meta && meta.badge) entry.badge = String(meta.badge).slice(0, 24);
    AR.history.push(entry);
    if (AR.history.length > 16) AR.history = AR.history.slice(-16);
    if (role === "assistant" && AR.liveReply && String(AR.liveReply.text || "").replace(/\s+/g, " ").trim() === clean) {
      clearTimeout(AR.replyTimer);
      AR.replyOpen = false;
      AR.liveReply = null;
    }
    renderChat();
  }

  function recordAssistantReply(data) {
    const live = AR.liveReply || {};
    const shown = String(live.text || (data && (data.reply || data.error)) || "").trim();
    if (!shown) return;
    const badge = live.badge || badgeFor(data || {});
    pushArHistory("assistant", shown, { action: data && data.action, query: data && data.query, badge });
    if (AR.liveReply && String(AR.liveReply.text || "").trim() === shown && AR.liveReply === live) {
      clearTimeout(AR.replyTimer);
      AR.replyOpen = false;
      AR.liveReply = null;
      renderChat();
    }
  }

  function resolveCommandPlace(data) {
    const p = data && data.place;
    if (p && p.location && validCoords(p.location.lat, p.location.lng)) return p;
    const idx = Number(data && data.place_index);
    if (Number.isFinite(idx) && idx >= 1 && AR.results[idx - 1]) return AR.results[idx - 1];
    return null;
  }

  async function ensureMapBox() {
    hideVisual();
    const card = $("#ar-map-card");
    if (card && card.classList.contains("has-app") && typeof window.closeWorldApp === "function") {
      try { await window.closeWorldApp(); } catch { /* ignore */ }
    }
    showMap(true);
  }

  async function applyBoxMode(target, visualPayload) {
    target = String(target || "").toLowerCase();
    if (target === "visual") {
      const item = (visualPayload && visualPayload.html) ? visualPayload : AR.visual;
      if (item && item.html) {
        showVisual(item);
        return true;
      }
      return false;
    }
    if (target === "app") {
      hideVisual();
      const card = $("#ar-map-card");
      if (card && card.classList.contains("has-app")) {
        card.classList.remove("hidden");
        return true;
      }
      if (typeof window.reopenWorldApp === "function") {
        try { return !!(await window.reopenWorldApp()); } catch { return false; }
      }
      return false;
    }
    if (target === "map") {
      await ensureMapBox();
      return true;
    }
    return true;
  }

  function clearVisualTimer() {
    if (AR.visualTimer) { clearTimeout(AR.visualTimer); AR.visualTimer = 0; }
  }

  async function handleVisualJob(data, badge) {
    const reply = String(data.reply || "").trim() || "Vega is working on the visual...";
    if (data.job_id) {
      const deadline = Date.now() + 420000;
      showReply("VEGA", reply, 0);
      setVoiceStatus("Vega is working on the visual...");
      while (Date.now() < deadline) {
        await new Promise((r) => { AR.visualTimer = setTimeout(r, 1500); });
        if (!AR.active) return;
        let st = null;
        try {
          const headers = {};
          try {
            const tok = sessionStorage.getItem("pixi_token") || "";
            if (tok) headers["X-Pixi-Token"] = tok;
          } catch { /* ignore */ }
          const res = await fetch(`/api/visual/status?job_id=${encodeURIComponent(data.job_id)}`, { headers });
          st = await res.json();
        } catch { st = null; }
        if (!st) continue;
        if (st.status === "queued" || st.status === "running") {
          if (st.status === "running") showReply("VEGA", "Vega is working on the visual...", 0);
          continue;
        }
        if (st.status === "done" || st.ok === true) {
          const shown = showVisual({ id: st.item_id, prompt: st.prompt, html: st.html });
          try { window.refreshVisualGallery?.(st.item_id || true); } catch { /* ignore */ }
          const doneMsg = shown
            ? (st.mode === "edit" ? "Updated the visual." : (st.mode === "load" ? "Showing the visual." : "Visual ready in the AR box."))
            : "The visual was generated, but it could not be displayed.";
          showReply(badge, doneMsg, 8000);
          setVoiceStatus("Hold mic to talk · same OpenCode brain as PIXI");
          return;
        }
        if (st.status === "error" || st.ok === false) {
          showReply(badge, st.error || "Visual generation failed.", 9000);
          setVoiceStatus("Hold mic to talk · same OpenCode brain as PIXI");
          return;
        }
      }
      showReply(badge, "Visual generation timed out.", 8000);
      setVoiceStatus("Hold mic to talk · same OpenCode brain as PIXI");
      return;
    }
    const item = data.visual && data.visual.html
      ? data.visual
      : (data.item_id ? { id: data.item_id, prompt: data.query || "", html: data.html || "" } : null);
    if (item && item.html && showVisual(item)) {
      showReply(badge, reply || "Showing the visual.", 6000);
    } else {
      showReply(badge, reply || "I couldn't open the visual.", 7000);
    }
  }

  async function handleCommandResult(data) {
    if (!data) { showReply("PIXI", "No response from the command brain."); return; }
    const badge = badgeFor(data);
    if (data.ok === false) {
      showReply(badge, data.reply || data.error || "I could not do that.", 8000);
      return;
    }
    const action = String(data.action || "chat").toLowerCase();
    const query = String(data.query || "").trim();
    const reply = String(data.reply || "").trim();

    if (action === "visual") {
      await handleVisualJob(data, badge);
      return;
    }
    if (action === "mode") {
      const target = String(data.mode || "map").toLowerCase();
      const ok = await applyBoxMode(target, data.visual);
      if (!ok) {
        if (target === "app") showReply(badge, "No application is clipped in the AR box yet.", 7000);
        else showReply(badge, reply || "There is no visual to show yet. Ask me to create one.", 7000);
      } else {
        showReply(badge, reply || (target === "map" ? "Back on the map." : target === "app" ? "Showing the app." : "Showing the visual."), 6000);
      }
      return;
    }
    if (action === "cancel") {
      await ensureMapBox();
      endRoute(true);
      showReply(badge, reply || "Navigation stopped.", 4500);
      return;
    }
    if (action === "recenter") {
      await ensureMapBox();
      AR.focusedResult = -1;
      AR.autoFitResults = false;
      AR.mapUserMoved = false;
      renderChatPlaces();
      showMap(true);
      updateMapPosition(true);
      showReply(badge, reply || "Recentered on your location.", 4500);
      return;
    }
    if (action === "search") {
      if (!query) { showReply(badge, reply || "What place or category should I look for?", 6000); return; }
      await ensureMapBox();
      setActiveChip(query);
      const inp = $("#ar-search-input");
      if (inp) inp.value = query;
      const list = await fetchPlaces(query, { render: true });
      if (!list.length) {
        showReply(badge, `I couldn't find "${query}" near your current location.`, 8000);
        return;
      }
      const first = list[0];
      const intro = reply || `Searching for ${query} near you.`;
      showReply(badge, `${intro} Closest match: ${first.name}${first.distanceText ? " · " + first.distanceText : ""}. Tap a result to navigate.`, 9000);
      return;
    }
    if (action === "navigate" || action === "eta") {
      let place = resolveCommandPlace(data);
      if (!place) {
        if (!query) { showReply(badge, reply || "Which place should I look for?", 6000); return; }
        await ensureMapBox();
        setActiveChip(query);
        const inp = $("#ar-search-input");
        if (inp) inp.value = query;
        const list = await fetchPlaces(query, { render: true });
        if (!list.length) {
          showReply(badge, `I couldn't find "${query}" near your current location.`, 8000);
          return;
        }
        place = list[0];
      }
      if (action === "eta") {
        const dir = await fetchDirections(place);
        if (dir && dir.ok) {
          const mins = Math.max(1, Math.round((Number(dir.durationSeconds) || 0) / 60));
          showReply(badge, `${place.name}: about ${mins} min by bike (${formatDist(dir.distanceMeters)})${place.distanceText ? " · " + place.distanceText + " away" : ""}.`, 10000);
        } else showReply(badge, (dir && dir.error) || "Could not estimate the trip.");
        return;
      }
      await navigateToPlace(place);
      return;
    }
    /* PC control / general conversation — agent.respond already ran through
       the same Freefall / OpenCode / PIXI pipeline as the main app. */
    if (data.mode && data.mode !== "current") {
      await applyBoxMode(data.mode, null);
    }
    let text = reply || "Done.";
    if (data.task_id && data.task_status) {
      text += `\n(${data.task_status}${data.assigned_to ? " · " + data.assigned_to : ""})`;
    }
    if (data.error && !reply) text = "I ran into a problem: " + data.error;
    showReply(badge, text, data.action === "pc" ? 13000 : 11000);
  }

  async function runCommand(text) {
    const clean = String(text || "").trim();
    if (!clean) return;
    if (AR.busy) { setVoiceStatus("Still working on the previous request…"); return; }
    AR.busy = true;
    const send = $(".ar-command-send");
    if (send) send.disabled = true;
    showReply("OPENCODE", "Thinking with PIXI's OpenCode brain…", 0);
    try {
      await ensureLocation();
      const brain = arBrainPayload();
      pushArHistory("user", clean);
      const res = await fetch("/api/ar/command", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text: clean,
          lat: validCoords(AR.loc.lat, AR.loc.lng) ? AR.loc.lat : null,
          lng: validCoords(AR.loc.lat, AR.loc.lng) ? AR.loc.lng : null,
          lang: ($("#lang") && $("#lang").value) || "auto",
          session_id: brain.session_id,
          history: brain.history,
          context: brain.context,
        }),
      });
      let data = {};
      try { data = await res.json(); } catch { data = { ok: false, error: `Command failed (${res.status})` }; }
      if (!res.ok && data.ok !== false) data = { ok: false, error: data.detail || data.error || `Command failed (${res.status})` };
      await handleCommandResult(data);
      recordAssistantReply(data);
    } catch (err) {
      const message = "Command failed: " + ((err && err.message) || "network error");
      showReply("PIXI", message, 8000);
      pushArHistory("assistant", message);
    } finally {
      AR.busy = false;
      if (send) send.disabled = false;
    }
  }

  async function findAndRoute(text, opts) {
    opts = opts || {};
    const query = String(text || "").trim();
    if (!query) return;
    if (!(await ensureLocation())) { showReply("PIXI", "I need your device location first."); return; }
    setActiveChip(query);
    const inp = $("#ar-search-input");
    if (inp) inp.value = query;
    const list = await fetchPlaces(query, { render: true });
    if (!list.length) { showReply("PIXI", `No nearby matches for “${query}”.`); return; }
    const place = list[0];
    if (opts.eta) {
      const dir = await fetchDirections(place);
      if (!dir || !dir.ok) { showReply("PIXI", (dir && dir.error) || "Could not estimate the trip."); return; }
      const mins = Math.max(1, Math.round((Number(dir.durationSeconds) || 0) / 60));
      showReply("ETA", `${place.name}: about ${mins} min by bike · ${formatDist(dir.distanceMeters)}.`, 9000);
      return;
    }
    await navigateToPlace(place);
  }

  /* ------------------------------------------------------------------ */
  /* voice: hold-to-talk -> WAV -> /api/ar/voice -> command brain        */
  /* ------------------------------------------------------------------ */
  function mergeFloat32(chunks) {
    let len = 0;
    for (const c of chunks) len += c.length;
    const out = new Float32Array(len);
    let off = 0;
    for (const c of chunks) { out.set(c, off); off += c.length; }
    return out;
  }
  function downsampleBuffer(buffer, from, to) {
    if (from === to) return buffer;
    const ratio = from / to;
    const length = Math.max(1, Math.round(buffer.length / ratio));
    const out = new Float32Array(length);
    let pos = 0;
    for (let i = 0; i < length; i++) {
      const start = Math.round(i * ratio);
      const end = Math.min(buffer.length, Math.round((i + 1) * ratio));
      let sum = 0, count = 0;
      for (let j = start; j < end; j++) { sum += buffer[j]; count++; }
      let sample = count ? sum / count : 0;
      /* gentle fade at the edges to avoid clicks */
      if (i < 96) sample *= i / 96;
      if (i > length - 97) sample *= Math.max(0, (length - 1 - i) / 96);
      out[pos++] = sample;
    }
    return out;
  }
  function encodeWav(samples, rate) {
    const buf = new ArrayBuffer(44 + samples.length * 2);
    const view = new DataView(buf);
    const write = (off, s) => { for (let i = 0; i < s.length; i++) view.setUint8(off + i, s.charCodeAt(i)); };
    write(0, "RIFF"); view.setUint32(4, 36 + samples.length * 2, true); write(8, "WAVE");
    write(12, "fmt "); view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
    view.setUint32(24, rate, true); view.setUint32(28, rate * 2, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true);
    write(36, "data"); view.setUint32(40, samples.length * 2, true);
    let off = 44;
    for (let i = 0; i < samples.length; i++) {
      const s = Math.max(-1, Math.min(1, samples[i]));
      view.setInt16(off, s < 0 ? s * 0x8000 : s * 0x7FFF, true);
      off += 2;
    }
    return new Blob([view], { type: "audio/wav" });
  }

  function speechLang() {
    const l = ($("#lang") && $("#lang").value) || "auto";
    if (l === "hi") return "hi-IN";
    if (l === "ur") return "ur-PK";
    if (l === "roman") return "en-IN";
    return "en-US";
  }
  function startBrowserSpeech() {
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SR) return;
    try {
      const rec = new SR();
      rec.lang = speechLang();
      rec.continuous = true;
      rec.interimResults = true;
      rec.maxAlternatives = 1;
      rec.onresult = (e) => {
        let interim = "";
        for (let i = e.resultIndex; i < e.results.length; i++) {
          const text = (e.results[i] && e.results[i][0] && e.results[i][0].transcript) || "";
          if (e.results[i].isFinal) AR.transcript += " " + text;
          else interim += text;
        }
        AR.interim = interim;
      };
      rec.onerror = () => {};
      rec.onend = () => {
        if (AR.mic && AR.mic.rec && AR.speechRec === rec) {
          try { rec.start(); } catch { /* ignore */ }
        }
      };
      AR.speechRec = rec;
      rec.start();
    } catch { AR.speechRec = null; }
  }
  function stopBrowserSpeech() {
    const rec = AR.speechRec;
    AR.speechRec = null;
    if (rec) { try { rec.onend = null; rec.stop(); } catch { /* ignore */ } }
  }

  async function startVoiceRecording() {
    if (AR.mic || AR.busy) return;
    if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function") {
      showReply("VOICE", "Microphone capture is not available in this browser. Type your command instead.");
      return;
    }
    const micBtn = $("#ar-mic");
    AR.transcript = "";
    AR.interim = "";
    try {
      if (micBtn) { micBtn.classList.add("recording"); micBtn.classList.remove("busy"); }
      setVoiceStatus("Listening… release to send to OpenCode", "rec");
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
        video: false,
      });
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) { stream.getTracks().forEach((t) => t.stop()); throw new Error("AudioContext unavailable"); }
      const ctx = new Ctx();
      const src = ctx.createMediaStreamSource(stream);
      const proc = ctx.createScriptProcessor(4096, 1, 1);
      const chunks = [];
      proc.onaudioprocess = (e) => { chunks.push(new Float32Array(e.inputBuffer.getChannelData(0))); };
      src.connect(proc);
      proc.connect(ctx.destination);
      AR.mic = { stream, ctx, src, proc, chunks, sampleRate: ctx.sampleRate || 48000, startedAt: Date.now(), rec: true };
      startBrowserSpeech();
    } catch (err) {
      if (AR.mic) stopMicNodes(AR.mic);
      AR.mic = null;
      if (micBtn) micBtn.classList.remove("recording");
      setVoiceStatus("Hold mic to talk · same OpenCode brain as PIXI");
      showReply("VOICE", "Microphone unavailable: " + ((err && err.message) || "permission denied") + ". You can type your command below.", 8000);
    }
  }

  function stopMicNodes(m) {
    try { m.proc.disconnect(); m.src.disconnect(); } catch { /* ignore */ }
    try { m.stream.getTracks().forEach((t) => t.stop()); } catch { /* ignore */ }
    try { m.ctx.close(); } catch { /* ignore */ }
  }

  async function stopVoiceRecording(cancelled) {
    const m = AR.mic;
    if (!m) return;
    m.rec = false;
    AR.mic = null;
    const micBtn = $("#ar-mic");
    if (micBtn) micBtn.classList.remove("recording");
    stopMicNodes(m);
    stopBrowserSpeech();
    if (cancelled) {
      setVoiceStatus("Hold mic to talk · same OpenCode brain as PIXI");
      return;
    }
    const duration = Date.now() - m.startedAt;
    const samples = downsampleBuffer(mergeFloat32(m.chunks), m.sampleRate, 16000);
    if (duration < 260 || samples.length < 1200) {
      setVoiceStatus("Hold the mic a little longer, then release", "rec");
      setTimeout(() => { if (!AR.mic) setVoiceStatus("Hold mic to talk · same OpenCode brain as PIXI"); }, 2400);
      return;
    }
    const blob = encodeWav(samples, 16000);
    const browserText = (AR.transcript || AR.interim || "").trim();
    AR.busy = true;
    if (micBtn) micBtn.classList.add("busy");
    if (micBtn) micBtn.disabled = true;
    setVoiceStatus("Transcribing with Groq Whisper…");
    showReply("VOICE", "Transcribing your voice…", 0);
    try {
      await ensureLocation();
      const brain = arBrainPayload();
      const form = new FormData();
      form.append("audio", blob, "ar-voice.wav");
      form.append("browser_text", browserText);
      form.append("lang", ($("#lang") && $("#lang").value) || "auto");
      form.append("lat", validCoords(AR.loc.lat, AR.loc.lng) ? String(AR.loc.lat) : "");
      form.append("lng", validCoords(AR.loc.lat, AR.loc.lng) ? String(AR.loc.lng) : "");
      form.append("session_id", brain.session_id);
      form.append("history", JSON.stringify(brain.history));
      form.append("context", JSON.stringify(brain.context));
      const res = await fetch("/api/ar/voice", { method: "POST", body: form });
      let data = {};
      try { data = await res.json(); } catch { data = { ok: false, error: `Voice request failed (${res.status})` }; }
      if (!res.ok && data.ok !== false) data = { ok: false, error: data.detail || data.error || `Voice request failed (${res.status})` };
      const transcript = String(data.transcript || browserText || "").trim();
      if (data.transcript) {
        const ci = $("#ar-command-input");
        if (ci) ci.value = data.transcript;
      }
      if (transcript) pushArHistory("user", transcript);
      if (!data.ok && data.error) {
        showReply("VOICE", data.error + (data.stt_error && data.stt_error !== "empty" ? ` (${data.stt_error})` : ""), 7000);
      } else {
        await handleCommandResult(data);
      }
      recordAssistantReply(data);
    } catch (err) {
      const message = "Voice request failed: " + ((err && err.message) || "network error");
      showReply("VOICE", message, 8000);
      pushArHistory("assistant", message);
    } finally {
      AR.busy = false;
      if (micBtn) { micBtn.disabled = false; micBtn.classList.remove("busy"); }
      setVoiceStatus("Hold mic to talk · same OpenCode brain as PIXI");
    }
  }

  /* ------------------------------------------------------------------ */
  /* phone hardware pairing                                              */
  /* ------------------------------------------------------------------ */
  function mobileStatusUI() {
    const m = AR.mobile;
    const connected = !!m.connected;
    const paired = !!(m.paired || m.connected);
    const btnText = $("#ar-mobile-btn-text"), dot = $("#ar-mobile-dot");
    if (btnText) btnText.textContent = connected ? "Phone Linked" : "Connect Phone";
    if (dot) dot.classList.toggle("on", connected);
    const toolPhone = $("#ar-tool-phone-sub");
    if (toolPhone) toolPhone.textContent = connected
      ? "Phone linked · camera + GPS + compass"
      : (paired ? "Paired · waiting for phone sensors" : "Not linked · scan QR to pair");
    const mp = $("#ar-mobile-modal-pip"), ms = $("#ar-mobile-modal-status");
    if (mp) mp.className = "ar-pip " + (connected ? "ok" : (paired ? "" : "ar-pip-dim"));
    if (ms) {
      if (connected) ms.textContent = "Phone connected" + (m.device ? " · " + shortText(m.device, 44) : "") + " — sensors live";
      else if (paired) ms.textContent = "Phone paired but offline — keep the phone page open on the same Wi-Fi";
      else if (m.code) ms.textContent = "Waiting for your phone to scan the QR code…";
      else ms.textContent = "No pairing session yet — click New QR.";
    }
  }

  function stopMobilePolling() {
    clearInterval(AR.mobile.poll);
    AR.mobile.poll = 0;
  }
  function startMobilePolling() {
    stopMobilePolling();
    AR.mobile.poll = setInterval(pollMobileStatus, 1500);
  }
  async function pollMobileStatus() {
    const code = AR.mobile.code;
    if (!code) return;
    try {
      const res = await fetch(`/api/ar/mobile/status?code=${encodeURIComponent(code)}`);
      const data = await res.json();
      if (data && data.ok) {
        applyMobileStatus(data, true);
      } else if (data && data.error === "Pairing session not found.") {
        /* Session expired or server restarted: keep UI honest. */
        const ms = $("#ar-mobile-modal-status");
        if (ms && !AR.mobile.connected) ms.textContent = "Pairing session expired — click New QR.";
      }
    } catch { /* ignore transient poll failures */ }
  }

  function applyMobileStatus(data, fromPoll) {
    const m = AR.mobile;
    if (!data) return;
    if (AR.mobile.code && data.code && data.code !== AR.mobile.code) return; /* old session */
    const wasConnected = m.connected;
    if (data.paired !== undefined) m.paired = !!data.paired;
    if (data.connected !== undefined) m.connected = !!data.connected;
    if (data.device) m.device = String(data.device);
    if (data.last_seen) m.lastSeen = Number(data.last_seen) || 0;
    if (data.sensors && typeof data.sensors === "object") {
      const s = data.sensors;
      if (validCoords(s.lat, s.lng) && !m.connected) {
        applyLocation(s.lat, s.lng, s.accuracy, "Phone GPS (last known)");
      }
      if (Number.isFinite(Number(s.heading)) && s.heading !== null && s.heading !== undefined && !m.connected && Date.now() / 1000 - (Number(s.heading_at) || 0) < 60) {
        setHeading(Number(s.heading), "phone");
      }
    }
    const wasMobileOption = AR.mobile.connected;
    if (wasConnected !== m.connected || fromPoll) {
      rebuildHardwareOptions();
      if (m.connected && !wasConnected) {
        m.everConnected = true;
        if (!AR.hardwareTouched || AR.hardware === "transparent" || AR.hardware === PHONE_SENSORS) {
          selectHardware(PHONE_SENSORS, false);
        } else {
          applyHardwareSource();
        }
        showReply("MOBILE LINK", "Phone connected. Using its sensors (GPS + compass) for AR.", 7000);
      } else if (!m.connected && wasConnected) {
        if (AR.hardware === PHONE_CAMERA || AR.hardware === PHONE_SENSORS) {
          AR.hardwareTouched = true;
          selectHardware("transparent", false);
        }
        showReply("MOBILE LINK", "Phone disconnected. AR navigation keeps the last known location.", 5500);
      } else if (m.connected && AR.hardware === "phone") {
        /* Poll fallback when a frame is present but WS events are delayed. */
      }
    }
    mobileStatusUI();
    renderHeading();
    void wasMobileOption;
    updateHardwareStatusForPhone();
  }

  function updateHardwareStatusForPhone() {
    if (AR.hardware !== "phone" || AR.applying) return;
    const fresh = AR.mobile.frameAt && Date.now() - AR.mobile.frameAt < 9000;
    setHardwareStatus(fresh ? "Visual hardware: phone camera + sensors" : "Visual hardware: phone camera (waiting for frames)");
    const mf = $("#ar-mobile-frame");
    if (mf) mf.classList.toggle("on", !!fresh);
  }

  function renderQrImage(url) {
    const img = $("#ar-mobile-qr");
    if (!img) return;
    const desktop = window.pixiDesktop;
    if (desktop && typeof desktop.qrDataUrl === "function") {
      Promise.resolve(desktop.qrDataUrl(url)).then((r) => {
        if (r && r.ok && r.dataUrl) img.src = r.dataUrl;
        else img.src = "https://api.qrserver.com/v1/create-qr-code/?size=230x230&margin=8&data=" + encodeURIComponent(url);
      }).catch(() => {
        img.src = "https://api.qrserver.com/v1/create-qr-code/?size=230x230&margin=8&data=" + encodeURIComponent(url);
      });
    } else {
      img.src = "https://api.qrserver.com/v1/create-qr-code/?size=230x230&margin=8&data=" + encodeURIComponent(url);
    }
  }

  async function createMobileSession() {
    const m = AR.mobile;
    const old = m.code;
    stopMobilePolling();
    if (old) {
      try { await fetch("/api/ar/mobile/disconnect?code=" + encodeURIComponent(old), { method: "POST" }); } catch { /* ignore */ }
    }
    m.code = ""; m.token = ""; m.url = ""; m.paired = false; m.connected = false; m.device = ""; m.lastSeen = 0; m.frameAt = 0; m.everConnected = false;
    const img = $("#ar-mobile-qr");
    if (img) img.removeAttribute("src");
    const codeEl = $("#ar-mobile-code"), urlEl = $("#ar-mobile-url");
    if (codeEl) codeEl.textContent = "······";
    if (urlEl) urlEl.textContent = "Creating secure pairing session…";
    mobileStatusUI();
    try {
      const res = await fetch("/api/ar/mobile/session", { method: "POST" });
      const data = await res.json();
      if (!data || !data.ok || !data.code) throw new Error((data && data.error) || "Could not create a pairing session");
      m.code = data.code;
      m.token = data.token || "";
      m.url = data.url || "";
      m.lanIp = data.lan_ip || "";
      m.port = data.port || 8767;
      m.expiresAt = data.expires_at || 0;
      if (codeEl) codeEl.textContent = m.code;
      if (urlEl) urlEl.textContent = m.url;
      renderQrImage(m.url);
      const mf = $("#ar-mobile-frame");
      if (mf) mf.classList.remove("on");
      rebuildHardwareOptions();
      mobileStatusUI();
      startMobilePolling();
    } catch (err) {
      if (urlEl) urlEl.textContent = "Could not start the phone link: " + ((err && err.message) || "network error");
      if (codeEl) codeEl.textContent = "------";
      mobileStatusUI();
    }
  }

  async function openMobileModal() {
    const modal = $("#ar-mobile-modal");
    if (!modal) return;
    AR.mobile.modalOpen = true;
    AR.section = "phone";
    modal.classList.remove("hidden");
    renderSectionUI();
    if (!AR.mobile.code) await createMobileSession();
    else { mobileStatusUI(); startMobilePolling(); }
  }
  function closeMobileModal() {
    AR.mobile.modalOpen = false;
    $("#ar-mobile-modal")?.classList.add("hidden");
    stopMobilePolling();
    if (AR.section === "phone") {
      AR.section = AR.route ? "navigation" : (AR.tool === "navigation" ? "navigation" : "camera");
    }
    renderSectionUI();
  }
  async function disconnectMobile() {
    const code = AR.mobile.code;
    stopMobilePolling();
    if (code) {
      try { await fetch("/api/ar/mobile/disconnect?code=" + encodeURIComponent(code), { method: "POST" }); } catch { /* ignore */ }
    }
    const m = AR.mobile;
    m.code = ""; m.token = ""; m.url = ""; m.paired = false; m.connected = false; m.device = ""; m.lastSeen = 0; m.frameAt = 0;
    const mf = $("#ar-mobile-frame");
    if (mf) { mf.classList.remove("on"); mf.removeAttribute("src"); }
    const img = $("#ar-mobile-qr");
    if (img) img.removeAttribute("src");
    const codeEl = $("#ar-mobile-code"), urlEl = $("#ar-mobile-url");
    if (codeEl) codeEl.textContent = "------";
    if (urlEl) urlEl.textContent = "Disconnected. Click Connect Phone to pair again.";
    if (AR.hardware === PHONE_CAMERA || AR.hardware === PHONE_SENSORS) {
      AR.hardwareTouched = true;
      await selectHardware("transparent", false);
    }
    rebuildHardwareOptions();
    mobileStatusUI();
    closeMobileModal();
    showReply("MOBILE LINK", "Phone hardware disconnected.", 4200);
  }

  function handleWsEvent(data) {
    if (!data || typeof data !== "object") return;
    const type = String(data.type || "");
    if (type === "ar.external_command") {
      const text = String(data.text || "").trim();
      const result = data.result && typeof data.result === "object" ? data.result : null;
      /* WhatsApp input arriving while AR mode is active: route it through
         the AR command brain result and show it in the AR chatbox,
         mirroring what runCommand does for typed AR chat input. */
      if (text) pushArHistory("user", text);
      if (result) {
        Promise.resolve(handleCommandResult(result))
          .then(() => recordAssistantReply(result))
          .catch((err) => {
            console.warn("AR external command failed:", err);
            showReply("PIXI", (result && (result.reply || result.error)) || "Could not apply that command.", 7000);
          });
      }
      return;
    }
    if (!type.startsWith("ar.mobile.")) return;
    const m = AR.mobile;
    /* Ignore phone events unless this desktop has an active pairing session.
       This prevents stale frames/sensors after Disconnect from driving the HUD. */
    if (!m.code) return;
    if (data.code && data.code !== m.code) return;
    if (type === "ar.mobile.status") {
      applyMobileStatus(data, false);
      return;
    }
    if (type === "ar.mobile.sensor") {
      if (validCoords(data.lat, data.lng)) applyLocation(data.lat, data.lng, data.accuracy, "Phone GPS");
      if (data.heading !== null && data.heading !== undefined && Number.isFinite(Number(data.heading))) {
        setHeading(Number(data.heading), "phone");
      }
      if (m.connected) m.lastSeen = Date.now() / 1000;
      return;
    }
    if (type === "ar.mobile.frame") {
      const frame = String(data.data || "");
      if (!frame.startsWith("data:image/")) return;
      m.frameAt = Date.now();
      const mf = $("#ar-mobile-frame");
      if (mf) {
        mf.src = frame;
        mf.classList.add("rear");
        if (AR.hardware === "phone") mf.classList.add("on");
      }
      updateHardwareStatusForPhone();
    }
  }

  /* ------------------------------------------------------------------ */
  /* multipurpose AR toolbox                                             */
  /* ------------------------------------------------------------------ */
  function sectionForTool(name) {
    if (name === "location" || name === "navigation" || name === "camera") return name;
    return AR.section || "camera";
  }

  function modeActionIcon(name) {
    if (name === "recenter") return '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="6.5"/><circle cx="12" cy="12" r="1.6" fill="currentColor" stroke="none"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3"/></svg>';
    if (name === "apps") return '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8M12 17v4"/></svg>';
    if (name === "phone") return '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="7" y="2.5" width="10" height="19" rx="2.4"/><path d="M10.5 18.5h3"/></svg>';
    if (name === "map") return '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m3 6 6-2 6 2 6-2v14l-6 2-6-2-6 2V6Zm6-2v14m6-12v14"/></svg>';
    if (name === "end-route") return '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M7 4v16M7 5h9l-2 4 2 4H7"/></svg>';
    return '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M14 6l-6 6 6 6"/></svg>';
  }

  function sectionMenuMeta(section) {
    if (section === "camera") {
      return {
        label: "Camera",
        icon: '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 8.5h3l1.4-2h7.2L17 8.5h3v10.2H4Z"/><circle cx="12" cy="13.4" r="3.2"/></svg>',
      };
    }
    if (section === "location") {
      return {
        label: "Location",
        icon: '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 21s7-5.6 7-11a7 7 0 1 0-14 0c0 5.4 7 11 7 11Z"/><circle cx="12" cy="10" r="2.4"/></svg>',
      };
    }
    if (section === "navigation") {
      return {
        label: "Navigation",
        icon: '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 3 3 10.4l7.8 2.8L13.6 21 21 3Z"/></svg>',
      };
    }
    if (section === "apps") {
      return {
        label: "Applications",
        icon: '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8M12 17v4"/></svg>',
      };
    }
    if (section === "phone") {
      return {
        label: "Phone",
        icon: '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="7" y="2.5" width="10" height="19" rx="2.4"/><path d="M10.5 18.5h3"/></svg>',
      };
    }
    return {
      label: "Map",
      icon: '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m3 6 6-2 6 2 6-2v14l-6 2-6-2-6 2V6Zm6-2v14m6-12v14"/></svg>',
    };
  }

  function renderModeTools() {
    const actionsEl = $("#ar-mode-actions");
    if (!actionsEl) return;
    const section = AR.section || "camera";
    const meta = sectionMenuMeta(section);
    actionsEl.innerHTML = `<div class="ar-mode-current" data-section="${esc(section)}">${meta.icon}<span>${esc(meta.label)}</span></div>`;
    mobileStatusUI();
  }

  function renderSectionUI() {
    const section = AR.section || "camera";
    document.querySelectorAll("#ar-menu-carousel .ar-menu-item").forEach((btn) => {
      const active = btn.dataset.tool === section;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", active ? "true" : "false");
    });
    const region = $("#ar-map-region");
    if (region) {
      region.classList.toggle("show-location", section === "location");
      const wasDest = region.classList.contains("nav-dest");
      const showDest = section === "navigation" && !AR.route && !AR.dockOpen;
      region.classList.toggle("nav-dest", showDest);
      if (!showDest && wasDest) resetDestSearch(true);
    }
    const card = $("#ar-map-card");
    if (card) card.classList.toggle("camera-mode", section === "camera");
    renderModeTools();
    updateArrow();
    if (AR.active && !AR.applying) syncCameraForMode();
  }

  function handleModeAction(action) {
    if (action === "recenter") {
      AR.focusedResult = -1;
      AR.autoFitResults = false;
      AR.mapUserMoved = false;
      renderChatPlaces();
      showMap(true);
      updateMapPosition(true);
      showReply("MAP", "Recentered on your location.", 4000);
      return;
    }
    if (action === "apps") {
      if (AR.dockOpen) closeAppDock();
      else triggerTool("apps");
      return;
    }
    if (action === "phone") {
      if (AR.mobile.modalOpen) closeMobileModal();
      else openMobileModal();
      return;
    }
    if (action === "map") { triggerTool("map"); return; }
    if (action === "end-route") { endRoute(false); return; }
    if (action === "exit") { exitAr(); }
  }

  function exitAr() {
    if (typeof window.setMode === "function") window.setMode("new");
    else { document.body.classList.remove("ar-mode"); onModeChange("new"); }
  }

  function showTool(name) {
    if (name !== "location" && name !== "navigation") name = "menu";
    AR.tool = name;
    if (name === "location" || name === "navigation") AR.section = name;
    if (name === "navigation") renderRoute();
    if (name === "location") setTimeout(() => { try { $("#ar-search-input")?.focus({ preventScroll: true }); } catch { /* ignore */ } }, 40);
    renderSectionUI();
    if (name === "navigation" && !AR.route) {
      setTimeout(() => { try { $("#ar-dest-input")?.focus({ preventScroll: true }); } catch { /* ignore */ } }, 60);
    }
  }

  function triggerTool(name) {
    if (name === "camera") {
      if (AR.dockOpen) closeAppDock();
      hideVisual();
      AR.tool = "menu";
      AR.section = "camera";
      renderSectionUI();
      return;
    }
    if (name === "location") {
      if (AR.dockOpen) closeAppDock();
      hideVisual();
      showTool("location");
      return;
    }
    if (name === "navigation") {
      if (AR.dockOpen) closeAppDock();
      hideVisual();
      showTool("navigation");
      return;
    }
    if (name === "map") {
      AR.tool = "menu";
      if (AR.dockOpen) closeAppDock();
      showMap(true);
      AR.section = AR.route ? "navigation" : "camera";
      renderSectionUI();
      return;
    }
    if (name === "apps") {
      if (AR.dockOpen) closeAppDock();
      else openAppDock();
      return;
    }
    if (name === "phone") {
      if (AR.dockOpen) closeAppDock();
      openMobileModal();
      return;
    }
    AR.tool = "menu";
    showTool("menu");
  }

  function setSection(name) {
    AR.section = name || "camera";
    renderSectionUI();
  }

  function syncHeaderClock() {
    const clockSrc = ($("#clock-text")?.textContent || "").trim();
    const weatherSrc = ($("#weather-text")?.textContent || "").trim();
    const c = $("#ar-clock-text"), w = $("#ar-weather-text");
    if (c) c.textContent = (clockSrc && clockSrc !== "--:--")
      ? clockSrc
      : new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    if (w) {
      const good = weatherSrc && weatherSrc !== "--°" && weatherSrc !== "--" && weatherSrc !== "--\u00b0";
      w.textContent = good ? weatherSrc : "—";
      w.style.opacity = good ? "1" : "0.55";
    }
  }

  /* ------------------------------------------------------------------ */
  /* PC applications overlay dock                                        */
  /* ------------------------------------------------------------------ */
  function setApps(apps) {
    AR.apps = Array.isArray(apps) ? apps.filter((a) => a && a.name) : [];
    if (AR.dockOpen) renderAppDock();
  }
  const DESKTOP_APP_ENTRY = {
    id: '__desktop__',
    name: 'Desktop (Whole Screen)',
    appId: '__desktop__',
    launch: 'desktop',
    kind: 'desktop',
    exe: '',
    icon: 'data:image/svg+xml;utf8,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="#7dd3fc" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8"/><path d="M12 17v4"/></svg>'),
  };

  function renderAppDock() {
    const list = $("#ar-app-dock-list");
    if (!list) return;
    const apps = [DESKTOP_APP_ENTRY].concat(AR.apps || []);
    if (!apps.length) {
      list.innerHTML = '<div class="ar-empty">No applications found from the desktop shell yet.</div>';
      return;
    }
    list.innerHTML = "";
    apps.forEach((app) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "ar-app-item";
      btn.title = "Open " + (app.name || "application") + " in the AR map box";
      if (app.icon) {
        const img = document.createElement("img");
        img.src = app.icon; img.alt = ""; img.draggable = false;
        img.onerror = () => { img.replaceWith(makeAppFallback(app)); };
        btn.appendChild(img);
      } else btn.appendChild(makeAppFallback(app));
      const span = document.createElement("span");
      span.textContent = app.name;
      btn.appendChild(span);
      btn.onclick = () => {
        closeAppDock();
        if (typeof window.openAppInWorldPanel === "function") {
          showReply("PC APP", "Opening " + app.name + " in the AR map box…", 5000);
          Promise.resolve(window.openAppInWorldPanel(app)).then((res) => {
            if (res && res.ok === false && res.error) showReply("PC OVERLAY", res.error, 7000);
          }).catch((err) => showReply("PC OVERLAY", String((err && err.message) || err), 7000));
        } else {
          showReply("PC OVERLAY", "Embedded app launcher is not available in this window.", 6000);
        }
      };
      list.appendChild(btn);
    });
  }
  function makeAppFallback(app) {
    const s = document.createElement("span");
    s.className = "ar-app-fallback";
    s.textContent = String((app && app.name) || "?").trim().charAt(0).toUpperCase() || "?";
    return s;
  }
  async function openAppDock() {
    const dock = $("#ar-app-dock");
    if (!dock) return;
    hideVisual();
    AR.dockOpen = true;
    AR.section = "apps";
    dock.classList.remove("hidden");
    if (!AR.apps.length) {
      const d = window.pixiDesktop;
      if (d && typeof d.listInstalledApps === "function") {
        try { setApps(await d.listInstalledApps()); } catch { /* ignore */ }
      }
    }
    renderAppDock();
    renderSectionUI();
  }
  function closeAppDock() {
    AR.dockOpen = false;
    $("#ar-app-dock")?.classList.add("hidden");
    if (AR.section === "apps") {
      AR.section = AR.route ? "navigation" : (AR.tool === "navigation" ? "navigation" : "camera");
    }
    renderSectionUI();
  }
  function toggleAppDock() { if (AR.dockOpen) closeAppDock(); else openAppDock(); }

  /* ------------------------------------------------------------------ */
  /* activate / deactivate                                               */
  /* ------------------------------------------------------------------ */
  function onModeChange(mode) {
    const active = mode === "ar";
    AR.active = active;
    const root = $("#ar-view");
    if (root) root.classList.toggle("hidden", !active);
    if (active) activate();
    else deactivate();
  }

  async function activate() {
    const root = $("#ar-view");
    if (!root) return;
    AR.bootstrapped = true;
    try { fetch("/api/ar/ping", { method: "POST" }).catch(() => {}); } catch (_) {}
    clearInterval(AR.pingTimer);
    AR.pingTimer = setInterval(() => {
      try { fetch("/api/ar/ping", { method: "POST" }).catch(() => {}); } catch (_) {}
    }, 60000);
    /* Reset transient state on each entry. */
    hideReply();
    clearVisual();
    AR.boxMode = "map";
    setVoiceStatus("Hold mic to talk · same OpenCode brain as PIXI");
    setLocUI();
    setHardwareStatus("Visual hardware: checking…");
    renderHeading();
    AR.tool = "menu";
    AR.section = "camera";
    AR.focusedResult = -1;
    renderChat();
    renderSectionUI();
    if (AR.dockOpen) closeAppDock();
    syncHeaderClock();
    clearInterval(AR.clockTimer);
    AR.clockTimer = setInterval(syncHeaderClock, 1000);
    showMap(true);
    mobileStatusUI();
    /* Gather hardware + location in parallel. */
    Promise.resolve(refreshDevices()).catch(() => {});
    const okLoc = await resolveInitialLocation();
    if (okLoc) { startGeolocationWatch(); }
    updateArrow();
    if (!AR._oriented) {
      AR._oriented = true;
      window.addEventListener("deviceorientationabsolute", onDeviceOrientationAbsolute, true);
      window.addEventListener("deviceorientation", onDeviceOrientation, true);
    }
    if (okLoc && AR.loc.source.includes("IP")) {
      /* Hint once so the user knows how to get precise device coordinates. */
      setVoiceStatus("Using approximate IP location — connect your phone for precise GPS & compass");
      setTimeout(() => { if (AR.active && !AR.mic) setVoiceStatus("Hold mic to talk · same OpenCode brain as PIXI"); }, 9000);
    }
  }

  function deactivate() {
    stopCameraStream();
    AR.mobile.modalOpen = false;
    $("#ar-mobile-modal")?.classList.add("hidden");
    stopMobilePolling();
    closeAppDock();
    clearVisual();
    if (AR.mic) { const m = AR.mic; AR.mic = null; m.rec = false; stopMicNodes(m); }
    stopBrowserSpeech();
    try { window.pixiStopSpeech?.(); } catch (_) {}
    try { fetch("/api/ar/deactivate", { method: "POST" }).catch(() => {}); } catch (_) {}
    const micBtn = $("#ar-mic");
    if (micBtn) micBtn.classList.remove("recording", "busy");
    setTransparentBackdrop(false);
    hideReply();
    clearTimeout(AR.resTimer);
    clearInterval(AR.clockTimer);
    AR.clockTimer = 0;
    clearInterval(AR.pingTimer);
    AR.pingTimer = 0;
    if (AR.mobile.modalOpen) AR.mobile.modalOpen = false;
    AR.tool = "menu";
    AR.section = "camera";
    AR.focusedResult = -1;
    renderSectionUI();
  }

  /* ------------------------------------------------------------------ */
  /* wiring                                                              */
  /* ------------------------------------------------------------------ */
  function bind() {
    const on = (sel, ev, fn) => { const el = $(sel); if (el) el.addEventListener(ev, fn); };

    const carousel = $("#ar-menu-carousel");
    if (carousel) {
      carousel.addEventListener("click", (e) => {
        const btn = e.target.closest("button[data-tool]");
        if (!btn) return;
        const tool = btn.dataset.tool;
        if (tool === "exit") { exitAr(); return; }
        triggerTool(tool);
      });
    }

    const modeActions = $("#ar-mode-actions");
    if (modeActions) {
      modeActions.addEventListener("click", (e) => {
        const btn = e.target.closest("button[data-action]");
        if (btn) handleModeAction(btn.dataset.action);
      });
    }

    on("#ar-hardware", "change", (e) => { selectHardware(e.target.value, true); });
    on("#ar-smart-camera-select", "change", (e) => { selectSmartCamera(e.target.value); });
    on("#ar-visual-map-btn", "click", () => { triggerTool("map"); });

    on("#ar-camera-trigger", "click", (e) => {
      e.stopPropagation();
      const dock = $("#ar-camera-dock"), trigger = $("#ar-camera-trigger");
      if (!dock) return;
      const open = !dock.classList.contains("open");
      dock.classList.toggle("open", open);
      if (trigger) trigger.setAttribute("aria-expanded", open ? "true" : "false");
    });
    const cameraMenu = $("#ar-camera-menu");
    if (cameraMenu) {
      cameraMenu.addEventListener("click", (e) => {
        const opt = e.target.closest("button[data-value]");
        if (!opt || opt.disabled) return;
        closeCameraPicker();
        selectHardware(opt.dataset.value, true);
      });
    }
    document.addEventListener("click", (e) => {
      const dock = $("#ar-camera-dock");
      if (dock && dock.classList.contains("open") && !dock.contains(e.target)) closeCameraPicker();
    });

    on("#ar-mobile-close", "click", closeMobileModal);
    on("#ar-mobile-modal", "click", (e) => { if (e.target && e.target.id === "ar-mobile-modal") closeMobileModal(); });
    on("#ar-mobile-refresh", "click", () => { createMobileSession(); });
    on("#ar-mobile-disconnect", "click", disconnectMobile);
    on("#ar-mobile-copy", "click", async () => {
      const url = AR.mobile.url;
      if (!url) return;
      const btn = $("#ar-mobile-copy");
      try {
        await navigator.clipboard.writeText(url);
        if (btn) { btn.textContent = "Copied"; setTimeout(() => { btn.textContent = "Copy link"; }, 1600); }
      } catch {
        const ta = document.createElement("textarea");
        ta.value = url; ta.style.position = "fixed"; ta.style.opacity = "0";
        document.body.appendChild(ta); ta.select();
        try { document.execCommand("copy"); if (btn) { btn.textContent = "Copied"; setTimeout(() => { btn.textContent = "Copy link"; }, 1600); } } catch { /* ignore */ }
        ta.remove();
      }
    });

    on("#ar-app-dock-close", "click", closeAppDock);
    const chatPlaces = $("#ar-chat-places");
    if (chatPlaces) {
      chatPlaces.addEventListener("click", (e) => {
        const btn = e.target.closest("button[data-place-idx]");
        if (!btn) return;
        const place = AR.results[Number(btn.dataset.placeIdx)];
        if (place) focusPlaceOnMap(place);
      });
    }
    on("#ar-map-toggle", "click", toggleMap);
    on("#ar-map-close", "click", () => showMap(false));
    on("#ar-route-map-btn", "click", () => showMap(true));
    on("#ar-route-cancel-btn", "click", () => endRoute(false));

    on("#ar-dest-form", "submit", (e) => {
      e.preventDefault();
      const inp = $("#ar-dest-input");
      const q = inp ? inp.value.trim() : "";
      if (q.length < 2) return;
      clearTimeout(AR.destTimer);
      const seq = ++AR.destSeq;
      AR.destResults = [];
      renderDestResults([], true);
      searchDestinations(q, seq);
    });
    on("#ar-dest-input", "input", (e) => {
      const q = String(e.target.value || "").trim();
      clearTimeout(AR.destTimer);
      if (q.length < 2) {
        resetDestSearch(false);
        return;
      }
      const seq = ++AR.destSeq;
      AR.destResults = [];
      renderDestResults([], true);
      AR.destTimer = setTimeout(() => searchDestinations(q, seq), 320);
    });

    on("#ar-search-input", "focus", () => {
      if (AR.section !== "location") {
        AR.tool = "location"; AR.section = "location"; renderSectionUI();
      }
    });
    on("#ar-search-form", "submit", (e) => {
      e.preventDefault();
      const inp = $("#ar-search-input");
      const q = inp ? inp.value.trim() : "";
      if (q.length >= 2) fetchPlaces(q, { render: true });
    });
    let searchDebounce = 0;
    on("#ar-search-input", "input", (e) => {
      const q = String(e.target.value || "").trim();
      clearTimeout(searchDebounce);
      if (q.length < 2) { AR.resultsQuery = ""; setActiveChip(""); return; }
      searchDebounce = setTimeout(() => fetchPlaces(q, { render: true }), 520);
    });
    const chips = $("#ar-chips");
    if (chips) {
      chips.addEventListener("click", (e) => {
        const btn = e.target.closest("button[data-q]");
        if (!btn) return;
        const q = btn.dataset.q;
        const inp = $("#ar-search-input");
        if (inp) inp.value = q;
        fetchPlaces(q, { render: true });
      });
    }

    on("#ar-command-form", "submit", (e) => {
      e.preventDefault();
      const inp = $("#ar-command-input");
      const text = inp ? inp.value.trim() : "";
      if (!text) return;
      if (inp) inp.value = "";
      runCommand(text);
    });

    const mic = $("#ar-mic");
    if (mic) {
      mic.addEventListener("pointerdown", (e) => {
        if (e.button != null && e.button !== 0) return;
        e.preventDefault();
        AR.recPtr = true;
        try { mic.setPointerCapture(e.pointerId); } catch { /* ignore */ }
        startVoiceRecording();
      });
      const release = (e) => {
        if (!AR.recPtr) return;
        AR.recPtr = false;
        try { if (e && e.pointerId != null && mic.hasPointerCapture(e.pointerId)) mic.releasePointerCapture(e.pointerId); } catch { /* ignore */ }
        stopVoiceRecording(false);
      };
      mic.addEventListener("pointerup", release);
      mic.addEventListener("pointercancel", (e) => { if (AR.recPtr) { AR.recPtr = false; stopVoiceRecording(true); } });
      mic.addEventListener("lostpointercapture", () => { if (AR.recPtr) { AR.recPtr = false; stopVoiceRecording(false); } });
      mic.addEventListener("keydown", (e) => {
        if (e.key !== " " && e.key !== "Enter") return;
        e.preventDefault();
        if (!e.repeat) startVoiceRecording();
      });
      mic.addEventListener("keyup", (e) => {
        if (e.key !== " " && e.key !== "Enter") return;
        e.preventDefault();
        stopVoiceRecording(false);
      });
    }

    /* Escape closes overlay layers in AR before leaving the mode. */
    window.addEventListener("keydown", (e) => {
      if (!AR.active) return;
      if (e.key !== "Escape") return;
      const cameraDock = $("#ar-camera-dock");
      if (cameraDock && cameraDock.classList.contains("open")) { closeCameraPicker(); return; }
      if (AR.mobile.modalOpen) { closeMobileModal(); return; }
      if (AR.dockOpen) { closeAppDock(); return; }
      if ($("#ar-map-card")?.classList.contains("has-visual")) { triggerTool("map"); return; }
      if (AR.resultsQuery) { AR.resultsQuery = ""; AR.results = []; AR.focusedResult = -1; AR.autoFitResults = false; renderResults([], false); drawSearchMarkers(); const i = $("#ar-search-input"); if (i) i.value = ""; return; }
    });

    if (navigator.mediaDevices && navigator.mediaDevices.addEventListener) {
      navigator.mediaDevices.addEventListener("devicechange", () => { if (AR.active) refreshDevices(false); });
    }
    /* If the device wakes its screen or the tab regains focus, refresh location. */
    window.addEventListener("focus", () => { if (AR.active && !AR.mobile.connected && Date.now() - AR.loc.updatedAt > 20000) resolveInitialLocation(); });

    /* Populate dock if apps were loaded before ARView attached. */
    const d = window.pixiDesktop;
    if (d && typeof d.listInstalledApps === "function") {
      Promise.resolve(d.listInstalledApps()).then((apps) => { if (!AR.apps.length) setApps(apps); }).catch(() => {});
    }
  }

  function init() {
    bind();
    ensureSessionId();
    setLocUI();
    renderHeading();
    renderChat();
    AR.section = AR.section || "camera";
    rebuildSmartCameraOptions();
    renderSectionUI();
    mobileStatusUI();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init, { once: true });
  else init();

  window.ARView = {
    onModeChange,
    handleWsEvent,
    setApps,
    embeddedAlpha() { return AR.active ? 180 : 255; },
    openMobile: openMobileModal,
    closeMobile: closeMobileModal,
    showMap,
    showVisual,
    hideVisual,
    boxMode,
    runCommand,
    setHeading,
    _state: AR,
  };
})();
