/* ==========================================================================
   PIXI Main Application UI for shared Visual Intelligence:
   capture + record buttons (New Mode & Character Workspace Mode), morphing
   timer badge, media library manager, chat media embedding and the shared
   camera device setting.  Manual captures are NEVER auto-sent to the Manager.
   ========================================================================== */
(function () {
  "use strict";

  const V = window.PIXIVision;
  if (!V) return;

  const $ = (s, r) => (r || document).querySelector(s);
  const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));
  const esc = (v) => String(v == null ? "" : v)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");

  const UI = {
    els: {},
    recorderTimer: 0,
    captureTimer: 0,
    recorderPreviewTimer: 0,
    mediaOpen: false,
    mediaItems: [],
    lastBorderAt: 0,
    wasRecording: false,
    panelItems: [],
  };

  function toast(msg, kind) {
    try {
      if (typeof window.toast === "function") { window.toast(msg, kind); return; }
    } catch (_) { /* ignore */ }
    console.warn("[PIXI vision]", msg);
  }

  function fmtElapsed(sec) {
    const s = Math.max(0, Math.floor(sec || 0));
    const m = Math.floor(s / 60);
    return `${String(m).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
  }

  function fmtDate(item) {
    const d = item.created_date || "";
    const t = (item.created_time || "").slice(0, 5);
    return [d, t].filter(Boolean).join(" ");
  }

  function mediaUrl(item) {
    return (item && item.url) || `/api/media/${encodeURIComponent((item && item.id) || "")}/file`;
  }

  /* ------------------------------------------------------------------ */
  /* chat embedding                                                      */
  /* ------------------------------------------------------------------ */
  function scrollBottom() {
    const m = $("#messages");
    if (m) m.scrollTop = m.scrollHeight;
  }

  function appendMediaCard(item, opts) {
    if (!item || !item.id) return null;
    const box = $("#messages");
    if (!box) return null;
    box.querySelector(".welcome")?.remove();
    const wrap = document.createElement("div");
    wrap.className = "msg media vision-media-msg" + (opts && opts.extraClass ? " " + opts.extraClass : "");
    wrap.dataset.mediaId = item.id;
    wrap.innerHTML = `
      <div class="badge">MEDIA</div>
      <div class="body">
        <div class="bubble vision-media-bubble">
          <div class="vision-media-frame">${renderMediaElement(item, true)}</div>
          <div class="vision-media-caption">
            <b>${item.media_type === "video" ? "Recording" : "Photo"}</b>
            <span>${esc(fmtDate(item))}${item.media_type === "video" ? " - " + Number(item.duration || 0).toFixed(1) + "s" : ""}</span>
          </div>
          ${item.description ? `<div class="vision-media-desc">${esc(item.description)}</div>` : ""}
          <div class="vision-media-meta">Saved to the shared media library - not sent to the Manager automatically.</div>
        </div>
      </div>`;
    box.appendChild(wrap);
    scrollBottom();
    return wrap;
  }

  function renderMediaElement(item, controls) {
    const url = esc(mediaUrl(item));
    if (item.media_type === "video") {
      return `<video class="vision-media-el" src="${url}" ${controls ? "controls preload=\"metadata\"" : "muted playsinline preload=\"metadata\""}></video>`;
    }
    return `<img class="vision-media-el" src="${url}" alt="${esc(item.description || "Captured photo")}" loading="lazy" />`;
  }

  /* ------------------------------------------------------------------ */
  /* composer buttons + recording badge                                  */
  /* ------------------------------------------------------------------ */
  function injectComposer() {
    if ($("#vision-capture-btn")) return;
    let host = $("#vision-media-pill");
    if (!host) {
      const bridge = $("#bridge");
      if (!bridge) return;
      host = document.createElement("div");
      host.className = "vision-media-pill";
      host.id = "vision-media-pill";
      host.setAttribute("aria-label", "Camera and media controls");
      host.innerHTML = `<span class="vision-pill-label">MEDIA</span>`;
      const hub = $(".hub-panel", bridge);
      if (hub) bridge.insertBefore(host, hub);
      else bridge.appendChild(host);
    }
    const actions = document.createElement("div");
    actions.className = "vision-actions";
    actions.innerHTML = `
      <button type="button" class="vision-btn" id="vision-capture-btn" title="Take a photo (saved to Media Library, not sent automatically)" aria-label="Take a photo">
        <svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 8.5h3l1.4-2h7.2L17 8.5h3v10.2H4Z"/><circle cx="12" cy="13.4" r="3.2"/></svg>
        <span class="vision-btn-lbl">Photo</span>
      </button>
      <button type="button" class="vision-btn vision-rec-btn" id="vision-record-btn" title="Start / stop recording" aria-label="Record video" aria-pressed="false">
        <span class="vision-rec-dot"></span>
        <span class="vision-btn-lbl">Record</span>
      </button>
      <button type="button" class="vision-btn" id="vision-media-btn" title="Media Library" aria-label="Open media library">
        <svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="8.5" cy="9.5" r="1.6"/><path d="m4 17 5-5 4 4 3-3 4 4"/></svg>
        <span class="vision-btn-lbl">Library</span>
      </button>
      <button type="button" class="vision-rec-badge hidden" id="vision-rec-badge" title="Stop recording" aria-label="Stop recording">
        <span class="vision-rec-pulse"></span>
        <span class="vision-rec-time" id="vision-rec-time">00:00</span>
        <span class="vision-rec-stop"><i></i></span>
      </button>`;
    host.appendChild(actions);

    UI.els.capture = $("#vision-capture-btn");
    UI.els.record = $("#vision-record-btn");
    UI.els.media = $("#vision-media-btn");
    UI.els.badge = $("#vision-rec-badge");
    UI.els.badgeTime = $("#vision-rec-time");

    UI.els.capture.addEventListener("click", () => onCaptureClick());
    UI.els.record.addEventListener("click", () => onRecordClick());
    UI.els.media.addEventListener("click", () => openLibrary());
    UI.els.badge.addEventListener("click", () => { V.stopRecording(); });

    // Small capture flash preview for the main app.
    const flash = document.createElement("div");
    flash.className = "vision-capture-toast hidden";
    flash.id = "vision-capture-toast";
    flash.innerHTML = `<img alt="Captured preview" />`;
    document.body.appendChild(flash);
    UI.els.captureToast = flash;
  }

  async function onCaptureClick() {
    if (UI.els.capture) UI.els.capture.disabled = true;
    try {
      const item = await V.capturePhoto({ source: "main" });
      if (!item) toast("Could not take a photo.", "bad");
    } catch (err) {
      toast(err.message || "Capture failed.", "bad");
    } finally {
      if (UI.els.capture) UI.els.capture.disabled = false;
    }
  }

  async function onRecordClick() {
    const state = V.state.recording.state;
    try {
      if (["INITIALIZING", "RECORDING"].includes(state)) await V.stopRecording();
      else if (!["STOPPING", "PROCESSING"].includes(state)) await V.toggleRecording("main");
    } catch (err) {
      toast(err.message || "Recording failed.", "bad");
    }
  }

  function showCapturePreview(dataUrl) {
    if (!dataUrl || !UI.els.captureToast) return;
    const img = $("img", UI.els.captureToast);
    if (img) img.src = dataUrl;
    UI.els.captureToast.classList.remove("hidden");
    clearTimeout(UI.captureTimer);
    UI.captureTimer = setTimeout(() => UI.els.captureToast.classList.add("hidden"), 1000);
  }

  function updateRecordingUI(rec) {
    const r = rec || V.state.recording;
    const state = r.state || "IDLE";
    const active = ["INITIALIZING", "RECORDING", "STOPPING", "PROCESSING"].includes(state);
    document.body.dataset.recordingState = state;
    if (UI.els.record) {
      UI.els.record.classList.toggle("recording", active);
      UI.els.record.classList.toggle("busy", state === "STOPPING" || state === "PROCESSING" || state === "INITIALIZING");
      UI.els.record.setAttribute("aria-pressed", active ? "true" : "false");
      UI.els.record.title = active ? "Stop recording" : "Start recording";
    }
    if (UI.els.badge) {
      UI.els.badge.classList.toggle("hidden", !active);
      UI.els.badge.classList.toggle("stopping", state === "STOPPING" || state === "PROCESSING");
      UI.els.badge.classList.toggle("failed", state === "FAILED");
      UI.els.badge.classList.toggle("done", state === "COMPLETED");
    }
    if (UI.els.capture) {
      UI.els.capture.disabled = state === "STOPPING" || state === "PROCESSING";
      UI.els.capture.title = "Take a photo (saved to Media Library, not sent automatically)" + (active ? " - available while recording" : "");
    }
    if (active && !UI.recorderTimer) {
      tickRecorder();
      UI.recorderTimer = setInterval(tickRecorder, 250);
    } else if (!active && UI.recorderTimer) {
      clearInterval(UI.recorderTimer);
      UI.recorderTimer = 0;
      tickRecorder();
    }
  }

  function tickRecorder() {
    if (!UI.els.badgeTime) return;
    UI.els.badgeTime.textContent = fmtElapsed(V.elapsedSeconds());
  }

  /* ------------------------------------------------------------------ */
  /* media library modal                                                 */
  /* ------------------------------------------------------------------ */
  function buildLibraryModal() {
    if ($("#vision-media-modal")) return;
    const modal = document.createElement("div");
    modal.className = "modal hidden vision-media-modal";
    modal.id = "vision-media-modal";
    modal.innerHTML = `
      <div class="modal-card vision-media-card">
        <header>
          <h2>Media Library</h2>
          <button class="icon-btn close" data-vision-close aria-label="Close">
            <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M6 6l12 12M18 6 6 18"/></svg>
          </button>
        </header>
        <div class="vision-media-toolbar">
          <label class="vision-filter"><span>Date</span><input type="date" id="vision-media-date" /></label>
          <label class="vision-filter"><span>Type</span>
            <select id="vision-media-type"><option value="">All</option><option value="image">Photos</option><option value="video">Videos</option></select>
          </label>
          <label class="vision-filter grow"><span>Search</span><input type="search" id="vision-media-q" placeholder="Subject, description..." /></label>
          <button type="button" class="btn ghost" id="vision-media-refresh">Refresh</button>
        </div>
        <div class="vision-media-count" id="vision-media-count"></div>
        <div class="vision-media-grid" id="vision-media-grid"></div>
        <div class="vision-media-empty hidden" id="vision-media-empty">No saved photos or recordings match this filter.</div>
      </div>`;
    document.body.appendChild(modal);
    modal.addEventListener("click", (e) => {
      if (e.target === modal || e.target.closest("[data-vision-close]")) closeLibrary();
    });
    $("#vision-media-refresh", modal).addEventListener("click", () => loadLibrary());
    $("#vision-media-date", modal).addEventListener("change", () => loadLibrary());
    $("#vision-media-type", modal).addEventListener("change", () => loadLibrary());
    let qTimer = 0;
    $("#vision-media-q", modal).addEventListener("input", () => {
      clearTimeout(qTimer);
      qTimer = setTimeout(() => loadLibrary(), 250);
    });
    $("#vision-media-grid", modal).addEventListener("click", async (e) => {
      const del = e.target.closest("[data-media-delete]");
      if (del) {
        const id = del.dataset.mediaDelete;
        if (!confirm("Delete this media item permanently?")) return;
        try {
          await V.deleteMedia(id);
          UI.mediaItems = UI.mediaItems.filter((it) => it.id !== id);
          renderLibrary();
          $$(`.vision-media-msg[data-media-id="${CSS.escape(id)}"]`).forEach((n) => n.remove());
          toast("Media deleted.");
        } catch (err) { toast(err.message || "Delete failed.", "bad"); }
        return;
      }
      const sendBtn = e.target.closest("[data-media-embed]");
      if (sendBtn) {
        const item = UI.mediaItems.find((it) => it.id === sendBtn.dataset.mediaEmbed);
        if (item) {
          const bubble = appendMediaCard(item);
          if (bubble) {
            closeLibrary();
            bubble.scrollIntoView({ behavior: "smooth", block: "end" });
            toast("Media embedded in chat.");
          }
        }
        return;
      }
      const card = e.target.closest("[data-media-open]");
      if (card) {
        const item = UI.mediaItems.find((it) => it.id === card.dataset.mediaOpen);
        if (item) previewItem(item);
      }
    });
  }

  async function loadLibrary() {
    const date = ($("#vision-media-date") || {}).value || "";
    const type = ($("#vision-media-type") || {}).value || "";
    const q = ($("#vision-media-q") || {}).value || "";
    try {
      UI.mediaItems = await V.listMedia({ date, type, q, limit: 120 });
    } catch (err) {
      UI.mediaItems = [];
      toast(err.message || "Could not load media.", "bad");
    }
    renderLibrary();
  }

  function renderLibrary() {
    const grid = $("#vision-media-grid");
    const empty = $("#vision-media-empty");
    const count = $("#vision-media-count");
    if (!grid) return;
    if (count) count.textContent = `${UI.mediaItems.length} item${UI.mediaItems.length === 1 ? "" : "s"}`;
    if (empty) empty.classList.toggle("hidden", UI.mediaItems.length > 0);
    grid.innerHTML = UI.mediaItems.map((item) => {
      const thumb = item.media_type === "video"
        ? `<video src="${esc(mediaUrl(item))}#t=0.1" muted playsinline preload="metadata"></video><span class="vision-play-badge">&#9654;</span>`
        : `<img src="${esc(mediaUrl(item))}" alt="${esc(item.description || "Saved photo")}" loading="lazy" />`;
      return `<article class="vision-media-item" data-media-open="${esc(item.id)}" data-id="${esc(item.id)}">
        <div class="vision-media-thumb">${thumb}
          <span class="vision-media-kind">${item.media_type === "video" ? "VIDEO" : "PHOTO"}</span>
        </div>
        <div class="vision-media-info">
          <b>${esc(fmtDate(item))}</b>
          <span>${item.media_type === "video" ? Number(item.duration || 0).toFixed(1) + "s" : ""}${item.subjects && item.subjects.length ? " " + esc(item.subjects.slice(0, 3).join(", ")) : ""}</span>
          ${item.description ? `<em>${esc(item.description)}</em>` : ""}
        </div>
        <div class="vision-media-item-actions">
          <button type="button" class="btn tiny" data-media-embed="${esc(item.id)}">Embed in chat</button>
          <button type="button" class="btn tiny ghost danger" data-media-delete="${esc(item.id)}" title="Delete">Delete</button>
        </div>
      </article>`;
    }).join("");
  }

  function previewItem(item) {
    let back = $("#vision-media-preview");
    if (!back) {
      back = document.createElement("div");
      back.id = "vision-media-preview";
      back.className = "vision-media-preview";
      back.innerHTML = `<button type="button" class="icon-btn close" aria-label="Close preview">&times;</button><div class="vision-media-preview-body"></div><div class="vision-media-preview-cap"></div>`;
      document.body.appendChild(back);
      back.addEventListener("click", (e) => {
        if (e.target === back || e.target.closest(".close")) back.classList.remove("open");
      });
    }
    const body = $(".vision-media-preview-body", back);
    const cap = $(".vision-media-preview-cap", back);
    body.innerHTML = renderMediaElement(item, true);
    cap.textContent = `${item.media_type === "video" ? "Recording" : "Photo"} - ${fmtDate(item)}${item.description ? " - " + item.description : ""}`;
    back.classList.add("open");
  }

  async function openLibrary() {
    buildLibraryModal();
    const modal = $("#vision-media-modal");
    if (!modal) return;
    UI.mediaOpen = true;
    modal.classList.remove("hidden");
    await loadLibrary();
  }

  function closeLibrary() {
    const modal = $("#vision-media-modal");
    if (modal) modal.classList.add("hidden");
    UI.mediaOpen = false;
    const prev = $("#vision-media-preview");
    if (prev) prev.classList.remove("open");
  }

  /* ------------------------------------------------------------------ */
  /* camera device setting (shared across all views)                     */
  /* ------------------------------------------------------------------ */
  function injectCameraSetting() {
    const body = $("#settings-modal .modal-body");
    if (!body || $("#vision-camera-select")) return;
    const section = document.createElement("section");
    section.id = "vision-camera-section";
    section.innerHTML = `
      <h3>Shared camera (New Mode, Character Workspace &amp; AR)</h3>
      <label class="field"><span>Camera device</span>
        <select id="vision-camera-select" class="camera-select"><option value="">Default camera</option></select>
      </label>
      <p class="muted small">One camera choice is shared by every PIXI view. Photos and recordings are saved to the Media Library; manual captures are never sent to the Manager automatically.</p>
      <p class="muted small" id="vision-camera-state">Camera idle.</p>`;
    const privacy = Array.from(body.querySelectorAll("section")).find((s) => /Privacy lock/i.test(s.querySelector("h3")?.textContent || ""));
    if (privacy) body.insertBefore(section, privacy);
    else body.appendChild(section);
    const sel = $("#vision-camera-select", section);
    sel.addEventListener("change", async () => {
      const id = sel.value || "";
      const label = (sel.options[sel.selectedIndex] || {}).textContent || "";
      const ok = await V.selectCamera(id, id ? label : "");
      if (!ok) toast("Could not switch camera.", "bad");
      refreshCameraSetting();
    });
    const stateEl = $("#vision-camera-state", section);
    V.on("camera-status", (info) => {
      if (stateEl) stateEl.textContent = `Camera ${info.status}${info.error ? ": " + info.error : ""}`;
    });
  }

  async function refreshCameraSetting() {
    const sel = $("#vision-camera-select");
    if (!sel) return;
    let cams = [];
    try { cams = await V.listCameras(); } catch (_) { cams = []; }
    const cur = V.CameraSelector.deviceId || "";
    const opts = ['<option value="">Default camera</option>'].concat(
      cams.map((c, i) => `<option value="${esc(c.deviceId)}">${esc(c.label || ("Camera " + (i + 1)))}</option>`)
    );
    sel.innerHTML = opts.join("");
    sel.value = cams.some((c) => c.deviceId === cur) ? cur : "";
  }

  function watchSettingsModal() {
    const modal = $("#settings-modal");
    if (!modal) return;
    const observer = new MutationObserver(() => {
      if (!modal.classList.contains("hidden")) refreshCameraSetting();
    });
    observer.observe(modal, { attributes: true, attributeFilter: ["class"] });
    modal.addEventListener("click", (e) => {
      if (e.target.closest("#open-settings")) refreshCameraSetting();
    });
  }

  /* ------------------------------------------------------------------ */
  /* wiring                                                              */
  /* ------------------------------------------------------------------ */
  function inArMode() {
    const body = document.body;
    const view = $("#ar-view");
    return !!(body && body.classList.contains("ar-mode")) || !!(view && !view.classList.contains("hidden"));
  }

  function bindVisionEvents() {
    V.on("capture-preview", (data) => { if (!inArMode()) showCapturePreview(data && data.dataUrl); });
    V.on("capture-complete", (item) => {
      // Manual captures are embedded in the main chat for local review only;
      // they are never auto-sent to the Manager. AR has its own Smart Box UI.
      if (item && !inArMode()) appendMediaCard(item, { extraClass: "just-captured" });
    });
    V.on("recording-complete", (data) => {
      if (data && data.item && !inArMode()) appendMediaCard(data.item, { extraClass: "just-recorded" });
    });
    V.on("remote-media", (item) => { if (item && !inArMode()) appendMediaCard(item); });
    V.on("recording", (rec) => updateRecordingUI(rec));
    V.on("error", (err) => toast((err && err.message) || "Vision error", "bad"));
    V.on("camera-status", (info) => {
      const stateEl = $("#vision-camera-state");
      if (stateEl) stateEl.textContent = `Camera ${info.status}${info.error ? ": " + info.error : ""}`;
    });
    V.on("media-deleted", () => { if (UI.mediaOpen) loadLibrary(); });
  }

  function init() {
    injectComposer();
    injectCameraSetting();
    watchSettingsModal();
    bindVisionEvents();
    updateRecordingUI(V.state.recording);
  }

  window.PIXIVisionMainUI = {
    init,
    appendMediaCard,
    openLibrary,
    closeLibrary,
    refreshLibrary: loadLibrary,
    _ui: UI,
  };

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init, { once: true });
  else init();
})();
