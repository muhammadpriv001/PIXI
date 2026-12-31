# Changelog

All notable changes to PIXI are documented in this file.

The format follows [Semantic Versioning](https://semver.org/) (`MAJOR.MINOR.PATCH`).
Only releases tagged with a SemVer version in the project history are documented;
unversioned commits are not listed separately. Entries are ordered newest first,
from the current release back to Version 1.0.0.

## [9.1.0] - 2026-12-31

Zero-API-cost self-hosted VLM/LLM + full-duplex NVIDIA PersonaPlex unified Google Colab Pro
gateway as PRIMARY across all PIXI LLM chains (with existing cloud providers as automatic
fallback), full-duplex binary WebSocket client, and automatic Colab notebook self-restart on
startup.

### Added
- **Unified Zero-API-Cost Colab Pro Gateway (`pixi/scripts/personaplex_colab.ipynb`):**
  upgraded the Colab notebook to host both **System 1** (NVIDIA PersonaPlex-7B `moshi.server` on
  `:8998`) and **System 2** (vision-capable vLLM OpenAI-compatible server on `:8000` —
  `Qwen/Qwen2.5-VL-7B-Instruct` on A100 40/80GB, or L4 native FP8 `Qwen/Qwen2.5-VL-3B-Instruct`
  with `--quantization fp8` on L4 24GB) behind a single `aiohttp` gateway on port **`8765`**
  (avoiding Colab's occupied `8080`) and a no-SIGPIPE `cloudflared` tunnel (with `localhost.run`
  SSH fallback). Exposes `GET /health`, `/v1/*` OpenAI-compatible VLM proxy (supporting images
  and `json_schema` guided decoding), `/api/chat`, and the unified binary WebSocket `/ws/app`
  (`0x00` handshake, `0x01` 24kHz Ogg/Opus audio, `0x02` live UTF-8 tokens, `0x03` JSON
  control/intent with `epoch_id` cancellation).
- **Colab Gateway Manager & OpenCode Auto-Wiring (`pixi/app/colab_gateway.py`, `pixi/app/main.py`):**
  persists `notebook_url`, `gateway_url`, `health_url`, `ws_url`, `vllm_model`, and `auto_restart`
  in git-ignored `pixi/data/colab_state.json`, caches 3-second `/health` probes, automatically
  syncs `pixi/opencode.json` (and `~/.config/opencode/opencode.json`) with a vision-enabled
  `colab` OpenAI-compatible provider, and exposes `GET /api/colab/status`, `POST /api/colab/config`,
  and `POST /api/colab/restart`.
- **Full-Duplex Binary WebSocket Client & Hardened Proxy (`pixi/static/personaplex-duplex.js`, `pixi/app/main.py`):**
  added `window.PixiDuplex` implementing the `0x00`/`0x01`/`0x02`/`0x03` protocol with live mic
  Opus streaming, real-time audio playback, streaming captions, and `epoch_id` barge-in/abort;
  hardened `/ws/personaplex/{persona_id}` for Windows `websockets` v14+ (`ssl.create_default_context()`,
  `family=socket.AF_INET`, `ping_interval=None`, auto-reconnect, `< 44 KB` binary chunking).
- **Self-Restarting Colab Launcher & Settings Guide (`pixi/scripts/colab_auto_restart.py`, `pixi/run.ps1`, `pixi/static/index.html`, `pixi/static/app.js`):**
  `run.ps1` / `run.cmd` probes `GET <health_url>` (3s timeout) on startup and automatically opens
  `notebook_url` + triggers `Ctrl+F9` (Run All) if Colab idled out (`PIXI_SKIP_COLAB_WAKE=1`
  disables it). Added **Settings -> Colab GPU Server** with live status, URL config, Save & Test,
  Wake Colab Now, Live Full-Duplex Voice toggle, and an inline 3-minute first-time setup guide.
- **Multimodal Chat Attachments — Paperclip, Drag-and-Drop & Paste (`pixi/app/main.py`, `pixi/app/agent.py`, `pixi/static/index.html`, `pixi/static/style.css`, `pixi/static/app.js`):**
  added `POST /api/chat/attach`, a paperclip button (`#attach-btn`), thumbnail/filename preview
  chips (`#chat-attachments`), drag-and-drop, and clipboard image paste (`Ctrl+V`) in the chat
  composer (up to 4 files per message). Supports images (`.png` including RGBA transparency,
  `.jpg`, `.jpeg`, `.jfif`, `.webp`, `.gif`, `.bmp`, `.tif`, `.tiff`, `.avif`, `.heic`) and
  documents (`.pdf`, `.docx`, legacy `.doc`, `.xlsx`/`.xlsm`, `.pptx`, `.rtf`, `.txt`, `.md`,
  `.csv`, `.tsv`, `.json`, `.xml`, `.yaml`, `.sql`, code/logs), routing them directly through
  `grok.complete_chain(..., profile="vision")` to the $0 Colab `Qwen2.5-VL` primary with automatic
  cloud vision fallback.

### Changed
- **$0 Self-Hosted Colab VLM as Primary Across All Chains (`pixi/app/grok.py`, `pixi/app/noca_provider.py`, `pixi/app/model_profiles.py`, `pixi/app/agent.py`, `pixi/app/config.py`, `pixi/.env.example`):**
  placed `colab/auto` (active Colab VLM) at index 0 of direct chat/JSON (`grok.py`), NOCA text &
  vision (`/api/noca/v1`), OpenCode CLI (`_model_chain` + `opencode.json`), and all model profiles
  whenever Colab `/health` reports `vllm_ready: true`, seamlessly falling back to the existing
  Groq/Gemini/Kilo/OpenRouter/OpenCode chain whenever Colab is offline.

### Removed
- **Unused `pixi/personas/` directory (`pixi/app/config.py`):**
  removed the empty legacy `PERSONAS_DIR` placeholder folder and stopped creating it at boot
  (character data lives in SQLite `pixi/data/pixi.db` and per-user `pixi/data/personaplex_profiles/`).

## [9.0.0] - 2026-12-27

Decepticon character and isolated red-team / security-maker runtime, Character Workspace
bubbles that follow moving characters, repository cleanup, and agent-ready setup docs.

### Added
- **Decepticon character & runtime (`pixi/app/decepticon/`, `pixi/scripts/create_decepticon.py`, `pixi/avatars/decepticon/`, `pixi/run.ps1`, `pixi/tests/test_decepticon.py`):**
  added the built-in red-hooded Decepticon operator (male voice, red/charcoal palette) with
  PIXI-side conversational routing (`brain.py`), an OpenAI-compatible token-gated proxy
  (`/api/decepticon/v1`) that reuses PIXI's existing provider chain, an engagement store
  with a hard scope-fingerprint approval gate, findings/report artifact readers, and runtime
  lifecycle endpoints (`GET /api/decepticon/status`,
  `POST /api/decepticon/runtime/{up,down,update}`). The Docker stack
  (`pixi/decepticon_runtime/`) tracks upstream `BitterSecurity/Decepticon` `main` with
  one-step rollback, keeps only postgres, neo4j, sandbox, the OpenShell gateway, langgraph,
  and a socat bridge named `litellm`, and mounts only the dedicated `workspace/` folder into
  the sandbox and langgraph containers. Red-team engagements run target-blind and isolated;
  maker mode runs with internet access.
- **Public-web sandbox image (`pixi/app/decepticon/runtime.py`):**
  added `_ensure_public_web_image()` to build `decepticon-public-web:local` once from
  upstream `containers/public-web.Dockerfile` so `web_search`/`web_fetch` work inside the
  sandbox; the build is non-fatal and reported as `public_web_image` in runtime status.
- **First-run Decepticon bootstrap (`pixi/run.ps1`):**
  the launcher now installs/starts Docker Desktop when available, prepares the Decepticon
  runtime, prints progress phases, and starts the isolated stack automatically
  (`PIXI_DECEPTICON_AUTOSTART=0` disables it).
- **Grounded findings follow-ups (`pixi/app/decepticon/brain.py`):**
  `decide()` now receives recent persona chat history; follow-up questions resolve the
  engagement by explicit id, ids mentioned in recent history, records with
  findings/reports, then newest; the `findings` action reads the actual finding/report files
  and produces a grounded explanation via the LLM with a deterministic fallback.
- **Agent-ready setup runbook (`README.md`):**
  added a copy-paste AI-agent setup section for non-technical Windows users covering
  prerequisites (`winget` commands plus OpenCode CLI), `.env` preparation without
  overwriting secrets, one-click launch, verification checks, and Decepticon recovery steps.

### Changed
- **Character Workspace bubbles track characters (`pixi/static/app.js`, `pixi/static/style.css`):**
  moved chat/thought bubbles into a floor-level `.ws-bubble-layer` overlay and positioned
  each bubble per tick above its character's head from the agent's live bounds, so bubbles
  follow both seated characters and characters walking around the office (including the
  manager) and stay clamped inside the floor.
- **Version bumped to `9.0.0` (`README.md`, `CHANGELOG.md`, `pixi/app/config.py`, `pixi/app/main.py`, `pixi/app/mcp.py`, `pixi/package.json`):**
  reconciled stale `5.2.4`/`7.0.0` constants and docs with the unified `9.0.0` release.

### Removed
- **Repository cleanup:**
  removed the stale `pixi/venv` virtualenv, unused root `src/` skeleton files
  (`src/main.rs`, `src/components/`), test engagement records/workspaces/reports, old
  `data/logs` captures, test screenshots, and `__pycache__` folders. Private/runtime data
  (`pixi/.env`, `pixi/data/`, avatars, `decepticon_runtime` secrets/images) was preserved.

## [8.3.0] - 2026-12-26

NVIDIA PersonaPlex conversational voice & personality engine, fast sub-2s Main & AR
chat routing, multi-character `team_round` handoffs, autonomous Character Workspace life,
live Google Calendar & Gmail API access for all characters, and WhatsApp QR bridge fixes.

### Added
- **NVIDIA PersonaPlex integration (`pixi/app/personaplex.py`, `pixi/app/main.py`, `pixi/scripts/setup_personaplex.ps1`, `pixi/scripts/personaplex_colab.ipynb`, `pixi/tests/test_personaplex.py`):**
  integrated [NVIDIA PersonaPlex](https://github.com/NVIDIA/personaplex) (`nvidia/personaplex-7b-v1`)
  for realistic character conversations with 18 voices (`NATF0–3`, `NATM0–3`, `VARF0–4`,
  `VARM0–4`), customizable per-character voice/tone/speaking-style profiles
  (`GET /api/personaplex/status`, `GET /api/personaplex/voices`,
  `POST /api/personas/{id}/personaplex`, `WS /api/personaplex/ws/{persona_id}`), and strict
  local per-user isolation under `pixi/data/personaplex_profiles/<user_scope>/` (git-ignored).
  Supports lightweight local CPU mode and remote GPU speech-to-speech via a ready-to-run
  Google Colab Pro L4 notebook (`personaplex_colab.ipynb`) with Cloudflare tunnel and
  configurable idle auto-shutdown.
- **Sequential multi-character `team_round` handoffs (`pixi/app/agent.py`, `pixi/app/ar.py`, `pixi/static/app.js`, `pixi/static/ar.js`):**
  added LLM-decided `team_round` orchestration (zero hardcoded keywords) so prompts like
  asking the crew to introduce themselves execute each character sequentially and play
  each response in that character's own voice via `speakSequence` in both Main and AR modes.
- **Autonomous Character Workspace life (`pixi/app/main.py`, `pixi/static/app.js`, `pixi/static/style.css`):**
  added `POST /api/workspace/life` so idle crew characters roam the workspace and share
  personality-aligned thought/chat cloud bubbles (`.ws-float-bubble.cloud`) with readable
  high-contrast text and full multi-line wrapping.
- **First-class Google Calendar & Gmail API routing (`pixi/app/agent.py`, `pixi/app/ar.py`):**
  added `action="google_api"` in `_director_decide()` for fast direct API answers and
  async TTL-cached `_google_context()` in `_maybe_context()`, providing live Calendar and
  Gmail data directly to the manager, all assigned crew characters, and AR mode without
  running heavy scripts.

### Changed
- **Fast Main & AR chat pipeline (`pixi/app/agent.py`, `pixi/app/ar.py`, `pixi/app/grok.py`):**
  switched `_director_decide()` and AR intent classification to fast direct HTTP
  `grok.json_task` calls with 20-second transient failure cooldowns (cutting typical chat
  turn latency from ~30–90s to ~1.3–1.7s) while keeping full contextual LLM routing with
  zero hardcoded keywords or hotwords.
- **Crew-aware routing & clean manager chat (`pixi/app/agent.py`, `pixi/app/orchestrator.py`, `pixi/static/app.js`):**
  injected the live crew roster into `_director_decide()` so addressing a single teammate
  routes only to that character (not the whole crew), added dynamic SQLite persona lookup
  (`_addresses_team_character()`) so `"ask mira..."` is not hijacked by WhatsApp, and
  filtered internal `role="team"` history entries out of user chat bubbles while keeping
  them in manager context.
- **Composer pill alignment (`pixi/static/style.css`):**
  aligned `.composer` as a clean pill-shaped input bar across both Main and Character
  Workspace modes.
- **Launcher robustness (`pixi/run.ps1`):**
  `Stop-PreviousPixi` now also terminates the PID stored in `data/whatsapp_bridge.lock`,
  and startup checks `node_modules/whatsapp-web.js` alongside Electron.

### Fixed
- **Google Calendar & Gmail unavailable for worker characters (`pixi/app/agent.py`):**
  replaced nonexistent `google.list_events()` and `google.list_messages()` calls in
  `_local_context()` with async `google.list_upcoming_events()` and
  `google.list_recent_emails()` via `_google_context()`.
- **WhatsApp QR code not appearing (`pixi/app/whatsapp_bridge.js`, `pixi/app/whatsapp_bridge.py`, `pixi/app/whatsapp_ws_server.py`, `pixi/static/app.js`):**
  removed the expired pinned WhatsApp Web build (`2.3000.1054241206-alpha` with
  `strict: true`) that caused 60-second `Client.inject()` timeouts, added Chrome/Edge
  auto-detection, automatic stale `.wwebjs_auth`/`.wwebjs_cache` recovery after repeated
  init failures, `LAST_QR` caching in the WebSocket relay, and live `status` updates in
  the Connect Mobile Device modal.

## [8.2.0] - 2026-12-26

NVIDIA NOCA desktop automation on an isolated virtual second monitor, free multi-provider
model chaining (Gemini, Kilo, OpenRouter, Groq, OpenCode), free built-in live web search,
unified PIXI UI / 3-mode control across Main, Character Workspace and AR, and UI polish.

### Added
- **NVIDIA NOCA desktop automation (`pixi/app/noca.py`, `pixi/scripts/setup_noca.ps1`):**
  replaced default PC-control automation with [NVIDIA NOCA](https://github.com/NVIDIA/NOCA),
  auto-starting local Windows `computer_controller` (`:8000`) and `terminal_controller` (`:8002`)
  with locally generated TLS certificates and bearer auth, plus automatic Windows compatibility
  patches for `msvcrt` runner locking and temporary task workspaces.
- **OpenCode-style NOCA model-chain proxy (`pixi/app/noca_provider.py`, `/api/noca/v1`):**
  loopback OpenAI-compatible proxy supporting `NOCA_MODEL` + `NOCA_MODELS` fallback chaining
  across Google AI Studio (`GEMINI_API_KEY` — live-verified `gemini-3.5-flash-lite`,
  `gemini-3-flash-preview`, `gemini-3.1-flash-lite`, `gemini-helium`, `gemma-4-26b-a4b-it`),
  Kilo Code (`KILO_API_KEY`), OpenRouter (`OPENROUTER_API_KEY`), OpenCode (`OPENCODE_API_KEY`),
  Groq (`GROQ_API_KEY`), NVIDIA NIM (`NVIDIA_API_KEY`), and custom OpenAI-compatible endpoints.
  Includes smart text-vs-vision routing, PNG-to-JPEG screenshot compression (preserving exact
  coordinates), Gemini `thought_signature` caching, tool-attached image adaptation, and
  oversized JSON-schema simplification for Gemini's constrained-decoding limits.
- **Virtual second-monitor isolation & zero-touch setup (`pixi/scripts/install_virtual_display.ps1`, `pixi/run.ps1`, `pixi/app/automation.py`, `pixi/electron/main.js`, `pixi/electron/embed_app.ps1`):**
  `run.ps1` automatically installs the signed Virtual Display Driver and NOCA runtime if missing.
  PIXI's Electron window stays pinned on Monitor 1 while NOCA and ribbon-launched apps open
  full-window maximized in separate windows (`--new-window` for browsers/VS Code) on Monitor 2,
  mirrored live edge-to-edge in PIXI's unified view-only `<video>` application box via Electron's
  hardware-accelerated `desktopCapturer` (with no automation cursor/border overlays).
- **100% free, zero-API-key live web search (`pixi/app/web_search.py`, `pixi/app/orchestrator.py`):**
  added DuckDuckGo HTML/Lite + Wikipedia OpenSearch grounding directly into PIXI's research
  specialist so any active LLM (Groq, OpenCode, Gemini, Kilo, OpenRouter) gets real, cited
  live web results without paid search APIs.
- **Full PIXI UI & 3-mode voice/chat control (`pixi/app/tools.py`, `pixi/app/orchestrator.py`, `pixi/app/ar.py`, `pixi/static/app.js`, `pixi/skillset.md`):**
  added `desktop_view` (`open`, `close`, `minimize_pixi`, `maximize_pixi`, `switch_mode` for
  Main `new`, Character Workspace `classic`, and AR `ar`) and `close_app` tools with semantic
  intent classification (`pixi_ui`, `close_app`, `close_both`, `noca`) and full app briefs in
  both the main orchestrator and AR command brain.
- **Dedicated media pill (`pixi/static/index.html`, `pixi/static/style.css`, `pixi/static/vision-main-ui.js`):**
  moved camera photo/record/library controls out of the chat composer into `#vision-media-pill`
  between the Chat Panel and Visual Hub, switching automatically to compact icon-only buttons
  while recording, morphed, or narrow.
- **Legacy fallback toggle (`PIXI_LEGACY_AUTOMATION_FALLBACK=0`):**
  Freefall and Agent S3 remain in the codebase as disabled fallbacks by default.

### Changed
- **OpenCode & direct HTTP model chains (`pixi/app/config.py`, `pixi/app/grok.py`, `pixi/.env.example`):**
  added `google/` + `gemini/` provider support and live-verified Gemini models to `OPENCODE_MODELS`
  and `NOCA_MODELS`.
- **Contextual follow-ups for NOCA (`pixi/app/orchestrator.py`, `pixi/app/noca.py`):**
  short desktop follow-ups (e.g. `"open the website"`) automatically pass recent chat turns as
  context to NOCA; completed runs whose assessor pauses on evidence formatting return `ok: true`
  with the assessor's conclusion, and genuine `awaiting_input` pauses surface NOCA's exact question.

### Fixed
- **Electron UI hang:** removed the cross-process Win32 `PixiAppViewport` popup window and GDI
  polling loop in favor of native `desktopCapturer` mirroring, eliminating Electron/PowerShell hangs.
- **AR mode stuck on thinking/processing & JSON errors (`pixi/app/ar.py`, `pixi/static/ar.js`):**
  enabled `prefer_direct=True` for fast AR intent classification, added geolocation/request timeouts
  in `ar.js`, stripped `<thought>`/`<think>` blocks before JSON parsing, and added `grok.json_task`
  + graceful chat fallbacks so non-JSON model replies never fail AR tasks.
- **Desktop routing accuracy (`pixi/app/orchestrator.py`):**
  fixed `"open ... on <name> google profile"` being misrouted to web research, fixed
  `_classify_desktop_intent()` calling nonexistent `grok.chat()` (now `grok.json_task()`), and
  prevented `"switch to AR mode"` from being intercepted by AR map navigation.

## [8.1.0] - 2026-12-25

Unified real-time Visual Intelligence across New Mode, Character Workspace and AR,
plus AR HUD, recording, and camera-action workflow fixes.

### Added
- **Shared camera & visual context:** one browser camera/stream service
  (`static/vision-core.js`) with a single 2 Hz sampler feeding
  `POST /api/vision/frame`; server pipeline produces throttled on-device object
  (existing RT-DETR / YOLO-World / ResNet18 taught objects), YuNet + SFace face,
  motion and tracking context with TTL, history and graceful failure handling.
  The Manager brain reads it via local context / semantic visual tools, never
  keyword routing.
- **Shared media library:** date-foldered storage `pixi/media/YYYY/MM/DD/images|videos`
  (git-ignored) with SQLite metadata (`media_items`), `/api/media/*` list, upload,
  stream, update, filter (date/type/text/subject) and delete.
- **Main app capture & recording:** capture/record buttons in the composer (both
  modes), shared `RecordingState` machine (`IDLE -> INITIALIZING -> RECORDING ->
  STOPPING -> PROCESSING -> COMPLETED/FAILED`), morphing timer badge with blinking
  dot and stop control, auto-embed in chat, media library manager, and a shared
  camera-device selector in Settings. Manual captures are never auto-sent.
- **AR Mode:** carousel Capture, Recorder and Media selection modes; neon-green
  capture preview centered above the chin (~1s), recorder live-feed preview above
  the chin while recording that morphs into a timer/stop pill, Smart Box media
  viewer with arrows only when several items match; AR context now carries
  smart-box/preview/recording state and the brain can emit `capture`, `record`,
  `media` actions.
- **Visual memory & teaching:** natural-language teaching of objects and
  (explicitly authorized) people into existing detectors/face templates,
  retrieval, update and forget; authorization gates for facial profiles.
- **Unknown-face investigation:** separate consent-gated, cached, rate-limited
  internet investigation service (Google Vision Web Detection / Bing Visual
  Search / SerpApi Google Lens) with `LOCAL_KNOWN`, `ONLINE_CANDIDATE`,
  `ONLINE_CORROBORATED`, `UNKNOWN`, `INVESTIGATION_PENDING`,
  `INVESTIGATION_FAILED`; candidates are never presented as confirmed.

### Changed
- **AR carousel:** shows a 5-item window (selected center + 2 items on each side),
  loops in both directions via arrows, wheel/trackpad scroll and drag, and uses a
  distinct capture icon. The back/exit control is outside the scrollable options,
  pinned to the extreme right of the carousel bar and styled to match the bar.
- **Fast camera actions:** character/manager camera capture, recording and camera
  status requests use semantic LLM tool-call routing (no keyword matching) to
  dispatch `vision_capture` / `vision_record` / `vision_status` directly, avoiding
  the slow OpenCode round trip for actionable camera commands.
- **Main chat UI:** moved the language selector from the chat input row to
  Settings; the media library grid shows a limited visible height (~15 items)
  and scrolls vertically when more items are present.

### Fixed
- **Autonomous camera activation:** the shared camera no longer has to be opened
  manually before PIXI can see. When a request semantically needs live sight, the
  assistant (`[[LOOK]]` signal in chat, manager/director, assigned tasks and
  `vision_context`) broadcasts `vision.command {action: "activate"}`; the
  connected view opens the shared camera with a hidden transient video owner,
  waits for a decodable frame, samples it, and releases the camera after
  `PIXI_VISION_ASSISTANT_IDLE_SEC`. Main-app capture and recording also acquire
  the shared camera on demand instead of failing with "Camera is not ready yet",
  and browser permission denial / missing camera / no connected view degrade to
  a clear error message.
- **Recording independence:** video recording now uses a dedicated recorder stream
  owner/hidden video and is not stopped by AR/chat/assistant view cleanup while
  the recording lifecycle is active; recorder ownership is released only after
  completion/failure.
- **Capture/record visibility:** AI-triggered captures/recordings surface in the
  AR chin preview and main-chat media events; saved AR smart-box videos autoplay
  when opened and remain clickable/controllable.
- AR status no longer shows provider/brain names ("OpenCode brain"); it now
  shows the actual Manager persona display name (`<Manager> is processing your
  command.`) via `GET /api/ar/manager`; voice status prompts likewise use the
  Manager name.

## [8.0.1] - 2026-12-24

Patch release for the AR live-vision workflow: fixes taught-object display/priority,
adds camera-device selection in Settings, and tightens smart-box behavior.

### Fixes / improvements
- **Taught-object formatting:** fixed mangled separators/inline layout in Settings
  taught-object list (name/category/count no longer run together).
- **Taught-object priority:** when taught embeddings exist, detection refinement now
  runs across modes so a matching trained object is prioritized over a generic label
  (e.g. `My Mobile` over `cell phone`, personal mug over generic mug); unmatched
  detections keep their general label.
- **Similarity default:** `PIXI_OBJECT_SPECIFIC_SIMILARITY` default lowered to `0.60`
  (still configurable) for more reliable real-camera matches.
- **Settings camera dropdowns:** added camera-device selectors for face enrollment and
  AR object-teaching live capture (with live stream switch for teaching capture).
- **Smart-box command behavior:** navigation/search/ETA/cancel/recenter commands update
  status/route state without auto-switching the smart box away from camera mode; panel
  changes only on explicit show/switch mode actions or manual carousel selection.
  Main-screen direction cue remains visible while a route is active.
- **UI:** AR compass/map/chat/smart-box borders thickened with stronger glow; degree
  symbol rendering fixed in AR UI.

## [8.0.0] - 2026-12-23

Version 8.0.0 adds real-time on-device body/hand tracking and throttled object
detection to the AR smart-box camera view, adds a main-app Settings flow for
teaching custom objects, and tightens AR smart-box behavior so commands update
status/state without stealing the camera panel unless explicitly requested.

### Live AR vision (smart box camera)
- **On-device pose tracking (MediaPipe Tasks Vision, browser):** runs Pose
  Landmarker in VIDEO mode on the smart-box camera (`lite` default, `full`
  fallback) with GPU->CPU fallback, 1 pose, no segmentation masks, EMA
  smoothing, and visibility gating. The overlay renders skeleton joints/lines
  and angle labels (elbows/knees/shoulders/hips/torso lean) directly on the
  camera feed.
- **Full hand joints:** adds MediaPipe Hand Landmarker (21 landmarks per hand,
  up to 2 hands) for finger/joint tracking; pose finger-detail points are
  suppressed to avoid duplicate "small hand" artifacts.
- **Object detection (backend, throttled):** smart-box frames are downscaled
  (default 640px wide, JPEG) and sent to `POST /api/ar/detect` with in-flight
  guard + FPS cap. Supports `open_vocabulary` (default), `known`, `specific`,
  and opt-in `combined` modes, lock target, prompt list, and last-box overlay
  persistence between ticks.
- **Backend object intelligence:** new `pixi/app/object_intelligence/` (lazy
  RT-DETR / YOLO-World / ResNet18 embedding refinement, IoU fusion, lock
  filtering) and AR vision routes (`/api/ar/vision/config`, `/status`,
  `/detect`, `/objects`) in `pixi/app/vision.py`.
- **Shared pose metrics:** mirrored pure-math metrics in
  `pixi/static/pose-metrics.js` and `pixi/app/pose_metrics.py` (visibility gate,
  EMA, angles, distances, proximity helpers).

### Main app settings: teach objects
- **AR object teaching (Settings modal):** upload photos, capture live camera
  photos, or provide a local folder path; name/category/description; taught
  object dropdown + delete; wired to local object-teaching backend endpoints
  (`GET/POST/DELETE /api/ar/objects`) with SQLite embedding storage.

### AR behavior and UI fixes
- **Smart-box rule-based control:** navigation/search/ETA/cancel/recenter/PC
  commands update route/search/status state but do not auto-switch the smart
  box away from camera mode unless an explicit panel show/switch command (mode
  action) or manual carousel selection requests it. Temporary work-panel
  restores are supported via brain `restore` flag.
- **Navigation cue:** main-screen direction cue remains visible when a route is
  active, even while smart box stays in camera mode.
- **UI polish:** camera feed/overlay use `contain` (no crop), angle labels only
  (no metrics box), degree-symbol rendering fixed, and AR chatbox/smart
  box/circular map/compass borders made thicker/more glowy.
- **Runtime fix:** `.mjs`/`.wasm` MIME types registered for MediaPipe assets.

## [7.0.1] - 2026-12-23

Version 7.0.1 polishes the AR / VR HUD: the map is now an always-on circular
component, the right-side smart box defaults to a live camera view with its own
camera-device picker, the main AR backdrop stays completely transparent by default,
and a connected phone's sensors always drive location and heading.

### What's new

- **Always-on circular map** (`pixi/static/index.html`, `pixi/static/ar.css`, `pixi/static/ar.js`) - moved the Leaflet map out of the bottom-right box into a circular component at the old bottom-left compass pocket (`left: 10%`, `top: 70.2%`, `width: 11.7vw`, `aspect-ratio: 1`) with a subtle cyan ring and drop shadow. Navigation dots, place and route markers, search results and live map updates render inside the circle and stay visible in every section and box mode.
- **Zoomed-out map** - reduced the default map zoom from 17 to 16 so more surrounding area fits in the circle.
- **Carousel cleanup and navigation-only search** - removed the Map option from the top-left carousel and replaced Places & Location with Camera View; the default section is now Camera. Location search was removed, leaving destination type-ahead search only in Navigation (plus map-pin focus for chat location pills).
- **Phone sensors option and automatic sensor use** - added Phone sensors (GPS + compass) and Phone camera + sensors to the visual-source dropdown. A connected phone's GPS and heading are applied whenever sensor events arrive, regardless of the selected visual source; connecting a phone selects Phone sensors automatically without turning on the phone camera. Phone camera streams are used only when explicitly selected.
- **Completely transparent main AR backdrop by default** - the main AR view no longer opens camera 0 automatically; it defaults to the transparent smart-glasses backdrop (including Electron overlay transparency) and only opens a webcam when explicitly chosen, falling back to transparent if a camera cannot be opened.
- **Camera-first smart box with device dropdown** - the right-side box defaults to a live camera view and shows a camera-device selector in its header. The selector lists camera devices only (no transparent option) and stays in sync with the selected webcam; the app dock and in-box visuals continue to replace the camera view when active. The new Camera View carousel button returns to this view.

### Why this matters

- Keeps the map permanently visible while freeing the right-side box for camera, apps and visuals.
- Makes phone pairing useful without forcing the phone camera, and lets mobile sensors take priority over desktop inputs.
- Keeps the main AR view see-through for smart glasses by default while webcam and smart-box camera views remain one pick away.

## [7.0.0] - 2026-12-23

Version 7.0.0 turns PIXI's memory into a living, growing companion memory:
memories are captured automatically as you talk, important calendar events are
imported, the companion matures through interaction, reflection is reliable and
LLM-backed memory work uses PIXI's automatic multi-model fallback chain.

### Automatic long-term memory from conversations (`pixi/app/memory.py`, `pixi/app/agent.py`)

- **Why memories were empty:** before this release, memories were only stored by
  explicit "remember ..." commands, the manual add button or history compression.
  Normal conversation turns were saved in `turns` but never turned into memories.
- **Automatic learning:** every user turn now runs `memory.observe_turn()`, which
  extracts durable, high-precision facts: identity/location/work, stable preferences,
  important people, projects and goals, promises/reminders, events/appointments and
  notable narrative facts. Greetings, questions and commands are skipped to keep
  the memory store clean.
- **History backfill:** existing conversations are processed automatically once on
  startup, so prior chats are not lost after upgrading.
- **Live updates:** new memories broadcast `memory.updated` over WebSocket, so an
  open Memory modal refreshes without manual reload.

### Calendar events worth remembering (`pixi/app/memory.py`, `pixi/app/google.py`)

- **Calendar → memory import:** `memory.sync_calendar()` pulls upcoming Google
  Calendar events and stores only the ones worth remembering (timed events, events
  with a location, description or attendees, and important keywords such as
  meetings, exams, deadlines, interviews, appointments, birthdays, flights, bills
  and renewals).
- **Sensible filtering:** cancelled events are archived/removed from active memory,
  low-signal all-day observances are skipped, and events are deduplicated by Google
  event ID with updates handled in place.
- **Richer event metadata:** `list_upcoming_events()` now returns `status`,
  `event_type`, `description` and `attendees`, enabling the importance heuristic.
- **Automatic + manual:** calendar sync runs periodically in the background and can
  be triggered with the **Sync calendar** button in the Memory modal.

### Companion growth and maturity (`pixi/app/memory.py`, `pixi/app/db.py`)

- **Schema v5 `companion_growth` table:** per-persona XP, interaction count,
  last-turn tracking, reflection timestamps and learned traits.
- **Interaction-driven stages:** PIXI grows from *New companion → Curious listener →
  Attentive helper → Trusted confidant → Close companion → Long-term partner →
  Mature companion → Kindred spirit* through real conversations and learning, not
  elapsed time alone.
- **Prompt guidance:** a compact growth context (level, stage, interactions,
  memory category counts and stage-specific behavioral guidance) is injected into
  chat prompts so PIXI naturally becomes more familiar, proactive and attentive as
  it matures, while never fabricating memories.
- **Memory modal growth panel:** shows level, progress bar, interaction and memory
  counts, XP to the next stage, and learned trait chips (preferences, projects,
  promises, events, calendar items, identity, insights).

### Reliable reflection and "Reflect now" (`pixi/app/memory.py`, `pixi/app/grok.py`)

- **LLM consolidation:** `memory.reflect()` reviews recent conversation turns and
  extracts higher-level durable insights (identity, preferences, relationships,
  projects, habits, promises, patterns) into inferred memories.
- **Reasoning-model JSON fix:** reasoning models such as `openai/gpt-oss-20b` could
  spend the entire token budget reasoning and return prose instead of JSON, causing
  the "Expecting value: line 1 column 1 (char 0)" error. `grok.json_task()` now
  extracts JSON from code fences/prose/embedded values and retries with
  `reasoning_effort="low"` and a larger token budget.
- **Graceful fallback:** if LLMs are unavailable, reflection falls back to
  lightweight heuristic consolidation with a friendly note instead of a raw parser
  error. Reflection also periodically reinforces frequently used memories and runs
  automatically in a background growth loop.
- **Working button:** the Memory modal's **Reflect now** action is wired to
  `POST /api/memory/reflect` and verified to store new insights with
  `used_llm: true`.

### Multi-model LLM fallback chain for memory and background work (`pixi/app/grok.py`)

- **Free-tier resilience:** memory reflection and other direct LLM JSON/text calls
  now use PIXI's ordered model chain instead of a single model, so quota/rate limits
  or an unavailable free model automatically roll over to the next one.
- **Same chain as the main brain:** uses the `background` model profile when set,
  otherwise `OPENCODE_MODEL` followed by `OPENCODE_MODELS`.
- **Provider-aware routing:** resolves `groq/...`, `openrouter/...`, `deepseek/...`,
  `xai/...` and direct configured credentials (including keys saved by opencode in
  `auth.json`). Providers without direct HTTP credentials are skipped there.
- **Failure handling:** API errors, timeouts, rate limits and invalid JSON trigger
  automatic failover; failed models are cooled down for `OPENCODE_MODEL_COOLDOWN`
  seconds, and the last working model is remembered and reused until it fails.
- **Full-chain fallback:** if all direct-provider models fail, reflection falls back
  to the main brain's `opencode` runner (`background` profile), covering free models
  reachable only through opencode/kilo gateways.
- **Per-model JSON retry:** each model in the chain gets the low-reasoning JSON retry
  before moving on, so one verbose reasoning model cannot block reflection.

### Memory modal UI fixes (`pixi/static/index.html`, `pixi/static/style.css`, `pixi/static/app.js`)

- Rebuilt the Memory modal styling with the app theme variables, aligned header,
  stats, search, filters, growth panel and actions, and responsive mobile layout.
- Added the missing visible **+** SVG icon on the add-memory button.
- Fixed the delete-button positioning rule that broke alignment inside memory cards.
- Added clear empty/search/error states, live WebSocket refresh on `memory.updated`,
  and real stored memory rendering with category/provenance/importance/actions.

### Database migration and cleanup (`pixi/app/db.py`)

- **Schema v5 migration:** adds `companion_growth` to existing databases safely and
  idempotently, alongside migrations v1-v4.
- **Active database migrated in place:** `pixi/data/pixi.db` was upgraded to schema
  v5 (31 tables) with growth state initialized, history backfilled and calendar
  memories imported.
- **Old DB copies removed:** legacy SQLite backups under `pixi/backups/` were deleted;
  only the active migrated database remains in use.

### New memory APIs (`pixi/app/main.py`)

- `GET /api/memory/growth` — companion growth snapshot and calendar sync status.
- `POST /api/memory/calendar/sync` — import memory-worthy calendar events.
- `POST /api/memory/reflect` — run reflection (LLM-assisted by default).
- `GET /api/memory` now also returns `growth` and `calendar` metadata.

## [6.0.1] - 2026-12-23

Version 6.0.1 makes the Desktop (Whole Screen) preview smoother and safer, restricts
desktop automation to the primary desktop, and lets you interrupt automation with text
or voice at any moment.

### What's new

- **Flicker-free double-buffered desktop preview** - the desktop clip now renders through persistent GDI offscreen surfaces with atomic `BitBlt` presentation and `StretchBlt` scaling, then paints on `WM_PAINT` via `BeginPaint`/`EndPaint`. Updates run at ~30 FPS with adaptive backoff and recovery, so slow frames are skipped instead of stretching the app, and all GDI resources are released cleanly when the preview closes.
- **Primary-desktop-only automation in Desktop mode** - when Desktop (Whole Screen) mode is active, Freefall, Agent S3, and OpenCode/JARVIS-style automation are confined to the primary desktop area. Supporting changes cover primary-bounds resolution and intersection, DPI awareness, `--primary-only` / `--display 1` runner flags, Python-side input/focus guards, and primary-only screenshot capture and prompts.
- **Automation preemption on text or voice input** - sending text or starting voice recording while automation is running stops the current automation, considers your input first, then decides whether to stop, resume, modify, or answer it. OpenCode/JARVIS subprocesses are tracked and aborted through a preemption epoch, active tasks are cancelled cleanly, and the UI reports preemption decisions over WebSocket.
- **Desktop-mode state sync and early voice interrupt** - the frontend reports Desktop mode changes on open, close, and clear, exposes desktop mode in `/api/control/state`, adds `/api/automation/desktop-mode` and `/api/automation/interrupt`, and notifies the backend as soon as voice recording begins.

### Why this matters

- Keeps the live desktop feed stable and easy on CPU/RAM in both the app box and AR mode.
- Prevents desktop automation from acting outside the primary desktop, avoiding accidental input on other monitors.
- Makes automation feel responsive: your latest instruction always takes priority, whether typed or spoken.

## [6.0.0] - 2026-12-22

Version 6.0.0 adds **Desktop (Whole Screen) clipping** so the AR/app box can act as a spatial desktop workspace.

### What's new

- **Desktop (Whole Screen) option in application clipping** — the app picker (main ribbon and AR Applications dock) now includes a `Desktop (Whole Screen)` entry. Selecting it clips a live view of the PC desktop into the same application box instead of embedding a single app window.
- **Whole-primary-screen feed, scaled to fit** — the preview captures the primary screen and letterboxes it to the box, so the full desktop stays visible at any box size.
- **Safe CPU/RAM capture path** — the desktop feed uses a GDI screen capture + scaled blit (no Magnifier/DWM GPU refresh loop), with guarded refresh/backoff so slow or failing frames are skipped instead of straining the app (important for AR mode).
- **PIXI stays on top** — the Electron desktop window is always-on-top, so apps opened behind PIXI can appear in the desktop feed while the PIXI workspace remains visible.
- **View-only by design (stable)** — the desktop clip is a safe live preview (no synthetic mouse/keyboard injection into the real desktop).

### Why this matters

- Makes the application box usable as an AR spatial workspace, not just an app embed.
- Keeps the feature stable on Windows by preferring a low-risk CPU capture path over fragile GPU/magnification hooks.

## [5.2.5] - 2026-12-21

Version 5.2.5 strengthens **action verification, permissions and security**. PIXI now
independently verifies what a tool actually did before reporting success, classifies
every action with an explicit risk category, binds approvals to the exact tool call
with expiry and single-use rules, records a redacted audit trail, and rejects replayed
voice recordings as proof of identity. Existing allow/ask/deny behavior, tools,
orchestration and desktop automation remain compatible.

### Independent action verification (`pixi/app/verification.py`)

- **Uniform tool results:** every tool execution returns a structured result with
  `ok`, `tool`, `action`, `status`, `output`, `error`, `verification`, `started_at`
  and `finished_at`.
- **Distinct outcomes:** verification separates `verified`, `uncertain`, `failed`,
  `not_executed` and `awaiting_approval`. `ok` is true only when the action was
  independently verified; a handler claiming success, an uncertain check, a denied
  action or an expired/rejected approval never reports success.
- **Independent evidence:** files are verified by read-back/existence checks, shell
  commands by exit status and output/effect checks, and desktop automation by the
  Freefall/Agent S3 engine evidence. When verification evidence is unavailable the
  result is `uncertain`, not success.
- **Agent reporting:** Freefall control, PC control and character tasks carry
  `verified`, `verification` and `raw_ok` so downstream task reporting only marks
  work successful after verification passes.

### Explicit risk categories and permissions (`pixi/app/policy.py`, `pixi/app/tools.py`)

- **Existing allow/ask/deny decisions are preserved.** New explicit risk categories
  classify each invocation as `read_only`, `reversible`, `destructive`,
  `security_sensitive`, `financial_external` or `system_modification`.
- **High-risk actions:** `destructive`, `security_sensitive`, `financial_external`
  and `system_modification` actions require stronger confirmation.
  Denials remain final: model/LLM-supplied approval fields, extra arguments or
  `auto_approve` flags cannot override a deny or skip approval for ask actions.
- **Coverage:** read-only commands, file creation, file deletion, software installs,
  admin/elevated commands, denied commands, WhatsApp sends/schedules and PC-control
  tasks are classified and routed through the same policy path.

### Bound, expiring approvals (`pixi/app/tools.py`)

- **Exact-call binding:** each approval stores a fingerprint of the tool name and
  arguments plus its risk category. Approving one command cannot authorize a
  different command, even with the same tool.
- **Single-use and expiry:** approvals expire automatically (and are rejected after
  expiry) and are consumed on use; rejected or expired approvals are never executed.
- **Stronger confirmation:** high-risk approvals require either the configured PIN
  or a typed per-approval phrase (`CONFIRM <last 6 characters of the approval ID>`).
  Approvals still pass through `request_approval` / `resolve_approval` and the
  existing API/UI flow.

### Redacted audit logging and schema v4 (`pixi/app/db.py`, `pixi/app/main.py`)

- **SQLite schema v4 migration** safely upgrades existing databases (after the
  automatic backup) and adds audit fields to `tool_runs` and `approvals`:
  request ID, tool, redacted arguments, permission/decision, risk, approval ID/status,
  execution result, verification status, error and start/finish timestamps.
  The migration is idempotent and handles legacy databases without the new columns.
- **Secret redaction:** passwords, tokens, API keys and similar values are redacted
  before being stored in audit rows or approval records; raw secrets are never
  persisted in the audit trail.
- **APIs and UI:** `/api/tools/runs` exposes the extended audit fields,
  `/api/approvals/{id}` accepts the confirmation value and reports
  expired/confirmation-required errors, and the frontend approval card displays the
  risk badge, confirmation input and errors while the tool-run list shows
  verification/audit details.

### Voice replay protection

- Recorded voice samples are fingerprinted so replaying the same audio is rejected
  by the voice endpoints instead of counting as fresh proof of identity.
- MFCC + GMM speaker verification alone is not accepted for sensitive operations;
  high-risk approvals require the PIN or typed per-approval phrase. Freshness and
  replay checks complement, rather than replace, speaker verification.

### Tests

- Added `pixi/tests/test_action_safety.py` with acceptance coverage for explicit
  risk categories, allow/ask/deny preservation, read-only commands, file creation,
  file deletion, software installs, admin commands, denied commands, handler
  claims that contradict reality, verification being unavailable, desktop-engine
  verification, rejected/expired approvals, argument binding, high-risk phrase/PIN
  confirmation, LLM-supplied approval fields, audit and approval redaction,
  voice replay protection, and schema v4 migration including legacy v3 databases.
- Total suite: **177 tests passing** (`unittest discover`) plus
  `node --check static/app.js`. No new third-party dependencies were added.

## [5.2.4] - 2026-12-21

Version 5.2.4 adds the **PIXI Intelligence Upgrade: proactive background monitoring**
plus project/remote integrations and safer approved automation. PIXI now runs
deterministic background checks on a configurable interval, persists deduplicated
notifications with quiet hours and acknowledgement/dismissal state, and surfaces
proactive findings in startup briefings, the "Your World" alerts panel and WebSocket
toasts - without continuous LLM calls.

### Deterministic proactive monitor (`pixi/app/monitor.py`)

- **Background checks** (no LLM polling):
  - **Calendar:** bounded look-ahead window (default 60 minutes) over the connected
    Google account, requesting up to 50 events in the window. Calendar unavailable or
    disconnected is handled as a clean skip/error.
  - **Overdue intentions/follow-ups:** open intentions past `due_at`.
  - **Failed background tasks:** persisted orchestrator tasks, in-memory character
    tasks and persisted background jobs.
  - **System health:** low battery while unplugged and low free disk space from the
    existing system snapshot provider.
  - **Local Git projects:** uncommitted changes, unpushed commits, unresolved merge
    conflicts, and being behind upstream. Watched project folders default to the PIXI
    checkout, can be configured in Settings or with `PIXI_MONITOR_PROJECT_PATHS`, and
    are added to PIXI's safe roots so approved project actions can open them.
  - **GitHub projects:** open issues assigned to the connected user, pull requests
    awaiting the user's review, and recent failed GitHub Actions workflow runs.
    Repositories can be configured in Settings / `PIXI_MONITOR_GITHUB_REPOS` or
    auto-detected from watched Git `origin` remotes; the optional token comes from
    Settings, `GITHUB_TOKEN` or `PIXI_GITHUB_TOKEN` and is stored locally only.
- **Bounded remote Git state:** project checks optionally run non-interactive
  `git fetch --quiet --prune` with a timeout before computing ahead/behind counts.
  Fetching is throttled per repository (default every 900 seconds), can be disabled
  in Settings / `PIXI_MONITOR_GIT_FETCH=0`, and failures never discard local state.
- **Persistent notifications:** SQLite schema v3 migration adds `monitor_notifications`
  (unique `dedupe_key`, source, priority, reason, message, JSON data, status,
  timestamps) and `monitor_state` (last-run timestamps, per-check failure counts,
  fetch throttle state). Duplicate findings are suppressed across restarts.
- **Priorities and quiet hours:** `low` findings are skipped; `normal` notices are
  suppressed during configurable quiet hours; `high`/`critical` notices bypass quiet
  hours. Every notification includes reason, timestamp, priority, source and concise
  message plus acknowledge/dismiss state.
- **Autonomy levels:**
  - **Level 1 - Inform:** notification only.
  - **Level 2 - Recommend:** notification includes a suggested action; still requires
    the user.
  - **Level 3 - Approved automation:** only explicitly allow-listed scopes run
    (`calendar.open`, `project.open`, `github.repo`, `github.issues`, `github.pulls`,
    `github.actions`). Every built-in scope dispatches through `tools.execute(...,
    auto_approve=False)`, so PIXI's existing allow/ask/deny policy and approval UI
    still apply. Project scope is restricted to watched folders; GitHub scopes accept
    validated `https://github.com/...` URLs only.
- **Startup briefing + UI:** startup greetings include a deterministic proactive
  notice section; the "Your World" panel shows proactive alerts with acknowledge and
  dismiss actions, a manual check button, live WebSocket updates, and Settings
  controls for enable/interval/look-ahead/quiet hours/autonomy/project paths/Git
  fetch/GitHub repos/token/approved scopes.
- **Operations:** monitor service starts and stops cleanly with PIXI, records last-run
  and failure state per check, and survives restart without re-sending notices.

### Tests

- Added `pixi/tests/test_monitor.py` covering startup briefing, upcoming calendar
  events, overdue intentions, failed background tasks, disabled monitoring, quiet
  hours, duplicate findings, monitor restart, unavailable external integrations,
  acknowledgement/dismissal, clean shutdown, autonomy levels and allow-listed
  automation, schema v3 migration, local Git project checks, bounded Git fetch,
  GitHub issue/PR/workflow checks and settings API contracts.
- Total suite: **154 tests passing** plus `node --check static/app.js`.

## [5.2.3] - 2026-12-21

Version 5.2.3 adds **character voice shaping** across every server-rendered TTS
provider and closes the limitations reported after the first voice-update pass:
pitch and tone now apply consistently to Edge, Fish and SAPI voices, built-in
characters have distinct defaults, persona tone/pitch controls exist in character
creation/editing and onboarding, custom characters store concrete defaults instead
of blank/null shaping, and old cached audio migrates safely with a one-time
regeneration path.

### Voice DSP engine (`pixi/app/voice_dsp.py`)

- **Universal local DSP:** WAV, MP3, OGG and FLAC audio is post-processed with
  existing `numpy`/`scipy`/`soundfile` dependencies - no new packages, model
  downloads, ffmpeg, network calls or paid APIs.
- **Duration-preserving pitch shift** (phase-vocoder time stretch + resampling)
  using a `-24..+24 Hz` control range mapped through `1 + pitch_hz/100` and
  clamped to safe ratio bounds. Mood pitch shifts are applied on top of the
  persona/base pitch.
- **Tone presets:** `natural`, `warm`, `soft`, `bright` and `crisp` via modest
  EQ/shelf curves; output is peak-safe and never clips.
- **Combined character presets:** `balanced`, `warm`, `soft`, `deep`, `bright`,
  `playful`, `energetic` and `crisp`, each setting tone and pitch together.
- **Resilient processing:** if DSP post-processing fails (for example invalid or
  unsupported audio), PIXI logs a warning and keeps the raw provider audio so
  speech output still works.

### Provider coverage and voice resolution

- **Edge (primary):** native Edge pitch is forced to `+0Hz` while Edge rate is
  retained; local DSP applies the character's pitch/tone consistently.
- **Fish Audio (optional):** Fish output also goes through the local DSP path;
  Fish-to-Edge fallback still works.
- **Windows SAPI/OneCore (optional):** local renderer keeps its own pitch/tone
  processing; audio is not double-processed.
- **Resolution priority:** explicit API `tone`/`pitch` overrides persona
  `voice_tone`/`voice_pitch`, which overrides built-in profile defaults, which
  override mood/style tone fallback.
- **Distinct built-in character shaping** (tone / pitch Hz): Pixi `warm/+4`,
  Atlas `crisp/-3`, Nova `bright/+10`, Kai `natural/-4`, Mira `soft/-3`,
  Vega `bright/+6`, Ember `bright/+9`, Sage `natural/-2`; unknown/custom voices
  default to `natural/0Hz`.

### Persona, character and onboarding controls

- `personas` gains `voice_tone` and `voice_pitch` columns with automatic
  migration/backfill, and built-in personas are seeded with their explicit
  defaults. User-tuned values are never overwritten.
- Persona create/update, onboarding, character creation from a brief or photo,
  and character editing persist tone/pitch. Blank tone or null pitch is
  **materialized** to the selected voice's defaults; explicit `0` pitch is kept.
  Existing custom characters with blank/null shaping are backfilled on startup.
- Persona and onboarding UIs now include a tone selector, pitch slider/value,
  preset buttons, a preview button, and live previews using the unsaved controls.
  Onboarding summarizes the selected voice tone and pitch.

### Speech API additions

- Persona/onboarding/character/TTS/speech request models accept
  `voice_tone`/`voice_pitch` (personas, onboarding, characters) or
  `tone`/`pitch` overrides (speech endpoints).
- `GET /api/speech/profiles` exposes available `tones`, combined `presets`,
  `pitch_range` (`-24..+24`) and the cache version; `POST /api/tts`,
  `/api/speech/plan`, `/api/speech/stream` and related speech endpoints forward
  tone/pitch overrides.
- Existing providers, API contracts, databases and paid/free provider behavior
  are preserved.

### Versioned TTS cache migration

- Cache keys include provider, voice, rate, pitch, tone and text, so different
  character shaping never collides.
- On first use, pre-tone cache files are moved once into a `legacy/` subfolder
  guarded by a `.cache-version` marker.
- Legacy audio is promoted lazily only when equivalent to the requested shaping
  (`natural` tone, `0Hz` pitch, and unchanged SAPI rate). Non-equivalent stale
  entries are removed and regenerated **once** with the new pitch/tone DSP;
  subsequent requests hit the normal cache. This also applies to the Fish-to-Edge
  fallback path.

### Desktop and browser playback

- PIXI's main application runs in **Electron**, which plays the server-rendered
  audio and therefore gets full DSP pitch/tone shaping for every provider.
- Browser `SpeechSynthesis` remains an explicit fallback that supports only an
  approximate pitch multiplier, not DSP-quality tone curves. That limitation is
  intentional and does not affect the Electron path.

### Tests

`pixi/tests/test_speech_upgrade.py` covers text preparation, streaming TTS,
profiles, mood delivery, universal DSP (WAV/MP3, duration/pitch checks), tone
presets and clipping safety, provider coverage, cache keys, persona overrides,
API persistence, default materialization, DB backfill, legacy cache migration,
equivalent promotion, stale-cache regeneration and SAPI promotion.

Full suite from `pixi/`:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
node --check static\app.js
```

Result at release: **125 tests passed** and JavaScript syntax check passed.

### Limitations

- Browser `SpeechSynthesis` pitch remains approximate; use the Electron app for
  full tone/pitch shaping.
- DSP pitch is a duration-preserving phase-vocoder shift, not a trained voice
  conversion model; very large shifts are clamped to avoid artifacts.
- Legacy cache entries are only promoted when their shaping is equivalent;
  other old audio is intentionally regenerated once.

## [5.2.2] - 2026-12-21

Version 5.2.2 finalizes the **long-term memory upgrade** and closes the limitations
reported after 5.2.0/5.2.1: memory management now has complete frontend-facing API
endpoints and UI controls, embeddings work offline without extra packages, contradiction
detection catches value changes and negation updates, and orchestrator tasks persist
across restarts.

### 🧠 Memory system (`pixi/app/memory.py`, `pixi/app/db.py`)

- **Five memory categories:** `semantic` (facts), `episodic` (events), `procedural`
  (how-to), `prospective` (promises/intentions) and `working` (current task context).
- **Provenance & quality:** every memory records `explicit`, `extracted`, `inferred`
  or `imported` provenance plus confidence, importance, tags, summary, optional expiry
  and usage metadata. Inferred memories are capped (importance/confidence ≤ 0.5),
  treated as "AI-inferred, unconfirmed" in prompts/context, and can never supersede an
  explicit user fact.
- **Hybrid retrieval:** FTS5 lexical search + local vector similarity + importance,
  recency, usage and persona factors, with per-result explanations. Duplicate memories
  are consolidated, superseded facts stay inspectable as history (`superseded_by`) and
  excluded from default recall.
- **Compact context builder:** deduplicated, sectioned, character-budgeted context
  (relevant memories, open promises, current projects, preferences, recent events,
  working memory, durable facts) injected into agent prompts.
- **Versioned migrations with backups:** `db.init()` backs up existing SQLite databases
  before structural changes, preserves memories/turns/FTS5, and applies idempotent
  migrations (`schema_migrations`). Never deletes memories.

### 🔎 Local embeddings that work out of the box (`pixi/app/embeddings.py`)

- **Optional Sentence Transformers** (`sentence-transformers`) is still supported for
  full semantic embeddings and loaded lazily when installed.
- **Built-in hashing embedder fallback:** when the optional package is missing or a
  model fails to load, PIXI automatically uses a dependency-free local hashing embedder
  (word stems, bigrams and character n-grams, normalized vectors stored as float32
  blobs in SQLite `memory_embeddings`). No cloud API, no downloads and no extra
  packages are required.
- **Modes:** `PIXI_EMBEDDINGS=auto` (default: ST if available, else hashing),
  `local`/`hash`/`builtin` (always hashing), `required`/`on`/`sentence` (require ST;
  fails soft without it) and `off` (FTS5-only).
- `GET /api/memory/embeddings/status` reports the resolved backend/model and
  embedded/missing counts; `POST /api/memory/embeddings/reindex` backfills vectors.

### 🔁 Improved contradiction / supersede detection

- Detects **state changes** (change cues), **negation polarity changes**
  ("I like tea" → "I do not like tea") and **same-frame value changes**
  ("favorite color is teal" → "... navy", "prefers dark mode" → "... light mode",
  "uses Groq for PIXI" → "... OpenRouter for PIXI").
- Avoids common false positives: compatible double-negations, additive value
  extensions and different predicate frames ("favorite color" vs "favorite food") do
  not supersede each other.
- Still a deterministic heuristic (plus optional embeddings), not a truth oracle:
  nuanced statements may be missed or flagged, and history is always preserved so
  superseded facts remain recoverable.

### 💾 Orchestrator task persistence (`pixi/app/orchestrator.py`)

- Tasks are now persisted to SQLite (`orchestrator_tasks`, schema migration v2) on
  create/update/step/cancel/complete; the 200 most recent snapshots are restored at
  startup. `GET /api/orchestrator/tasks` and `POST /api/orchestrator/cancel` now see
  tasks after a restart. Persistence is best-effort so orchestration still works if
  the database is unavailable.
- Specialist execution still depends on the existing integrations and their
  availability (OpenCode, Freefall, WhatsApp bridge, network providers).

### 🖥️ Memory panel UI (`pixi/static/`)

- Memory cards now show category, provenance (with an unconfirmed warning for
  inferred memories), kind, importance, confidence, tags, timestamp and
  archived/superseded state.
- Added category filter, "Archived" and "Superseded" toggles, importance +/− buttons,
  Archive/Restore and Delete actions, plus an embeddings index status line with a
  **Reindex** button.
- Notes view only lists active (non-archived) notes.

### 🔌 Memory API surface (`pixi/app/main.py`)

`GET/POST /api/memory`, `GET/PATCH/PUT/DELETE /api/memory/{id}`,
`GET /api/memory/recall`, `GET /api/memory/similar`,
`GET /api/memory/embeddings/status`, `POST /api/memory/embeddings/reindex`,
`POST /api/memory/{id}/archive`, `POST /api/memory/{id}/importance`,
`GET/POST /api/memory/intentions`, `POST /api/memory/intentions/{id}/resolve`,
`POST /api/memory/chunk`. Existing endpoints and auth behavior are preserved.

### 🧪 Tests

`pixi/tests/test_memory_upgrade.py`, `pixi/tests/test_memory_api.py`,
`pixi/tests/test_orchestrator.py` and `pixi/tests/test_voice_upgrade.py`.
Run from `pixi/`:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

### ⚠️ Limitations

- The built-in hashing embedder provides dependency-free lexical/vector similarity,
  not full neural semantic understanding; install `sentence-transformers` (or point
  `PIXI_EMBEDDING_MODEL` at a local model) for true semantic embeddings.
- Contradiction/supersede detection remains heuristic; review superseded history if a
  nuanced update is misclassified.
- Orchestrator task persistence is local SQLite only; in-flight work is not resumed
  after restart (completed/cancelled/failed snapshots are restored).

## [5.2.1] - 2026-12-21

Version 5.2.1 adds a **central intelligence / orchestration layer** in front of
PIXI's existing brains. It introduces explicit request planning, task lifecycle
tracking, permission and approval handling, specialist dispatch, outcome
verification and cancellation — built as a small in-memory coordinator rather than
a new agent framework, and without changing any existing integration, API contract,
dependency set, database schema or paid-provider requirement.

### 🧭 Central orchestrator (`pixi/app/orchestrator.py`)

- **Classification into structured categories:** `conversation`, `pc_control`,
  `research`, `memory`, `system_information`, `calendar`, `email`, `media`, `ar`,
  `multi_step_task`, `clarification_required`, `messaging` and `visual` (the last
  two map existing WhatsApp and Vega integrations cleanly). Each decision carries a
  route, category, specialist, confidence and reasoning tier.
- **Heuristic-first routing with LLM fallback:** `agent.decide_route()` now delegates
  to `orchestrator.route_request()`. Clear requests are classified locally; the
  existing `_llm_decide_route()` decider is retained and only consulted when the
  heuristic is uncertain. The six public routes (`whatsapp`, `spotify`, `pc_control`,
  `task`, `chat`, `visual`) are unchanged.
- **Task lifecycle:** every request is tracked through
  `received → planning → awaiting_confirmation → running → verifying → completed`
  (or `failed` / `cancelled`), with task IDs, timestamps, plan steps, context,
  result payloads and current action state.
- **Clarification and approvals:** vague or unsafe requests are detected before
  execution. Ambiguous commands (for example "open it" or a bare "schedule a
  meeting") become `clarification_required` instead of guessing. Destructive or
  sensitive actions pass through the existing policy checks and can pause in
  `awaiting_confirmation` for explicit user approval.
- **Context gathering:** relevant recent conversation turns and stored memories are
  gathered per request/persona and attached to the task for planning.
- **Planning separated from execution:** requests are turned into an explicit ordered
  plan (`build_plan` / `plan_request`) before dispatch. The plan is visible on the
  task record and updated as steps run or fail.
- **Specialist layer over existing integrations:** dispatch targets specialist
  handlers that call PIXI's existing code paths — memory recall/store, system /
  environment / calendar / email information, research and multi-step tasks via the
  existing task/worker flow, AR via `ar.py`, media/Spotify via `spotify.py`, WhatsApp
  via `whatsapp.py`, and PC control / opening apps via the existing Freefall
  supervisor (with Agent S3 fallback). No integration was rewritten.
- **Reasoning-tier selection:** selects a reasoning tier/effort (`light` vs
  `capable` profiles) from request complexity without probing models or adding
  providers.
- **Structured results and independent verification:** execution returns structured
  results; an independent `verify_outcome()` step checks that the concrete result
  matches what was requested before a task is marked `completed`. Failures from tools
  are reported as `failed` rather than claimed as success.
- **Cancellation:** tasks can be cancelled while queued or running; cancelled tasks
  do not report completion.
- **In-memory task registry:** the last 200 task snapshots are kept in memory (no new
  database tables or migrations).

### 🔌 API and agent integration

- `POST /api/route` response is enriched with orchestrator classification details
  (`category`, `specialist`, reasoning tier, message, verification) while preserving
  existing keys (`route`, `source`, `reason`, etc.).
- `GET /api/orchestrator/tasks` returns recent task snapshots.
- `POST /api/orchestrator/cancel` cancels a task by `task_id`.
- `agent.respond()` coordinates requests through the orchestrator while preserving
  WhatsApp, Spotify, director/manager, character, visual and direct-handler flows and
  their response keys. External direct handlers are tracked to completion.

### 🧪 Tests (`pixi/tests/test_orchestrator.py`)

22 new unit tests cover classification and routing, LLM fallback, clarification,
planning, task lifecycle/statuses, approvals, permission checks, specialist dispatch,
reasoning-tier selection, structured results, verification, cancellation, task
listing and API helpers. Run from `pixi/`:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

All 43 tests pass (22 orchestrator + 21 existing voice-upgrade tests).

### ⚠️ Limitations

- Orchestrator tasks were **in-memory only** in 5.2.1 and did not persist across
  restarts (fixed in 5.2.2 with SQLite persistence).
- The orchestrator is a lightweight coordinator, not a full multi-agent framework;
  complex planning remains heuristic-driven.
- Specialist execution still depends on the existing integrations and their own
  availability (OpenCode, Freefall, WhatsApp bridge, network providers).
- Calendar and email specialists surface existing available information/actions
  rather than adding new calendar/email provider integrations.

## [5.2.0] - 2026-12-21

Version 5.2.0 upgrades the **voice-input pipeline**, adds dedicated audio
validation/VAD, improves multilingual transcription handling and metadata, and
adds confidence-aware confirmation for uncertain dangerous commands — while
preserving the existing login, enrollment, speaker verification, chat and
WhatsApp flows.

### 🎙️ Audio validation, VAD and silence trimming (`pixi/app/audio.py`)
- **Format validation** for browser WAV, WhatsApp voice notes and other common
  audio containers (OGG, MP3, M4A, WebM, FLAC, AIFF), with safe handling of
  empty, corrupted and unsupported audio.
- **Consistent normalization** to 16 kHz mono PCM, with duration measurement.
- **Silence and near-silence detection** plus **voice activity detection (VAD)**.
- **Silence trimming** removes unnecessary leading/trailing silence before
  transcription/mood analysis.
- **Configurable minimum and maximum recording duration** via environment
  variables.
- **Optional Silero VAD** backend: uses a local TorchScript model path if
  configured, loads it once and reuses it, and never downloads a model at
  startup. If unavailable, PIXI falls back to the lightweight energy VAD.
- **Voice pipeline order is fixed**:
  1. Receive audio
  2. Validate/normalize audio + VAD
  3. Verify speaker (existing MFCC + GMM system, unchanged)
  4. Analyze mood
  5. Transcribe
  6. Pass verified text to the agent
- Unverified audio still never reaches the assistant's execution tools.
  Speaker verification remains independent of transcription.

### 🌐 Multilingual transcription and metadata
- Preserves the existing free **Google Web Speech** integration in `stt.py`.
- Preserves the existing TTS orchestration/profiles/cache pipeline
  (no paid provider or API key added; there is no Whisper/Groq STT integration
  in the current codebase to preserve).
- Supports **English, Urdu, Hindi, Roman Urdu, Roman Hindi, and mixed
  English/Urdu/Hindi** speech. Automatic language mode (`auto`) tries locales
  without forcing one language; the browser recognizer is skipped in `auto`
  mode so the server-side multilingual path handles it.
- Transcription responses now include metadata:
  - transcript text
  - requested and detected language
  - provider and model
  - processing duration
  - confidence **only when the provider exposes a meaningful value**
    (Google Web Speech returns none, so PIXI reports `null` instead of
    inventing one)
  - error/failure reason
- **Optional contextual vocabulary** helps recognise PIXI, persona/character
  names, common apps, project names, technical terms and user-defined terms.
  Only explicit alias mappings are normalized; PIXI never replaces the user's
  words with guessed technical terminology.

### 🛡️ Confidence-aware command handling
- If a transcript is uncertain and the command looks potentially dangerous
  (for example "Delete the old project folder."), PIXI asks the user to repeat
  or confirm the exact target instead of silently executing it.
- Ordinary conversation does not require confirmation.
- Because Google Web Speech provides no confidence score, server-side
  dangerous commands are treated conservatively and require confirmation.
- New `/api/chat/voice` response fields: `transcription`, `audio`,
  `needs_confirmation`, and (when required) `confirm_prompt` / `confirmation`.
- `/api/voice/verify` now validates/normalizes uploads before scoring while
  preserving existing speaker verification behavior.

### 🧪 Tests
Run the voice-upgrade test suite from `pixi/`:

```powershell
cd pixi
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The tests cover valid/corrupted/empty audio, 8 kHz stereo conversion, silence
and background noise, trimming, min/max duration, Silero fallback, vocabulary
normalization, transcription metadata, dangerous-command confirmation,
unrecognised speaker blocking, and `/api/voice/verify` validation.

### ⚠️ Limitations
- MFCC + GMM speaker recognition is **not** reliable protection against replayed
  or synthesized recordings. Adding VAD does not make it secure; sensitive
  operations remain protected by existing authentication and approval
  mechanisms.
- Silero ONNX models currently fall back to energy VAD; only local TorchScript
  models are loaded.
- Live network transcription for each language was not exercised offline.

## [5.1.0] - 2026-12-21

Version 5.1.0 adopted a set of Jarvis-inspired capabilities as independent, clean-room Python modules for the MIT-licensed PIXI codebase (no Jarvis source code was copied).

### Jarvis-inspired upgrades
- **Centralized safety policy** (`pixi/app/policy.py`) — allow/ask/deny decisions plus `check_read`, `check_write`, `classify_command`, `check_url`, `check_fetch` and `redact`.
- **Screenshot grounding and loop guard** (`pixi/app/automation.py`) — `ShotMap`, `shot_map`, `shot_units`, `shot_fits`, `to_screen`, `LoopGuard`, `PlanGuard` and `hands_off_apps`.
- **Second-brain notes vault** (`pixi/app/secondbrain.py`) — local vault locations (`_raw`, `_context`, `_research`, `projects`, `.agents`), `AGENTS.md`/`CLAUDE.md` rules and read-only `_raw`.
- **Persistent scheduled/background jobs** (`pixi/app/jobs.py`) — SQLite storage, due/catch-up scheduler, per-job JSON + Markdown artifacts and `run_due`.
- **Constrained ink / walkthrough overlay** (`pixi/app/ink.py`, `pixi/static/ink.js`) — validated draw actions (`point`, `arrow`, `rect`, `label`, `card`, `list`, `table`, `timeline`, `flow`) and walkthrough navigation.
- **Spoken-prose filtering and sentence segmentation** (`pixi/app/speech.py`) — `prose()`, `split_sentences()`, `beats()`, `chunks()` and filler beats for TTS.
- **Per-job model profiles and local models** (`pixi/app/model_profiles.py`) — profiles (`main`, `coding`, `background`, `vision`, `fast`, `local`) with Ollama/LM Studio probing.
- **Redacted diagnostics export** (`pixi/app/diagnostics.py`) — `collect()`, `export_markdown()`, `save_export()` without leaking keys, tokens or PINs.
- **Safe local skills from the notes vault** (`pixi/app/extensions.py`) — skills from `.agents/skills` and `pixi/skills/`, screened by `policy.check_skill`.
- **Safe local MCP client** (`pixi/app/mcp.py`) — opt-in servers, `check_mcp_server` / `check_mcp_call` validation and stdio/HTTP JSON-RPC.

### Compatibility
- Existing multi-character brains, manager/worker flows, WhatsApp, Spotify, AR, native app embedding, the OpenCode model chain, SQLite memory and MIT licensing were preserved.
- Modules integrate through existing flows (`tools.py`, `freefall.py`, `agent.py`, `main.py`) without architectural rewrites or new paid API requirements.

## [5.0.0] - 2026-12-21

Version 5.0.0 adds a complete **AR / VR HUD mode** to PIXI — a full-window,
camera-backed augmented-reality cockpit with navigation, map search, live compass,
voice commands, phone hardware pairing, and PC application launching — while keeping
every existing desktop, character, WhatsApp, Spotify, Freefall and visual feature.

### 🥽 AR / VR HUD mode (frontend)
- **Full-screen AR view** toggled from the workspace toolbar (`AR` segment). It renders
  a live camera feed or optional **completely transparent** smart-glasses backdrop
  behind a sci-fi HUD frame (`hud.png`).
- **Top-left application menu** with six slots: Places & Location, Navigation, Map,
  PC Applications, Connect Mobile Device, and a gold-accented Exit AR button. The menu
  is borderless, tilted (takedown slant), and keyboard/click accessible.
- **Top-center clock + weather** pulled from PIXI's local data, styled as a large
  borderless overlay.
- **Inner top-right status** shows the currently selected section with a larger icon
  and label on a takeoff slant; **far top-right route metrics** show distance, ETA,
  duration and route status in the same slanted, borderless treatment.
- **Left AR chat panel** connected to the same OpenCode brain as PIXI. It streams full
  assistant replies without truncation, preserves paragraphs/newlines, shows history,
  and renders clickable **location pills** for map-marked results (top nearby matches);
  tapping a pill focuses that marker on the map.
- **Map / application box** (bottom-right region): zoomed-in interactive Leaflet map
  with dark tiles, user marker, route polyline and turn-by-turn steps, search box,
  category chips (Coffee, Food, Fuel, Pharmacy, Groceries, Parks, ATMs, Hotels), and
  result pins. Search auto-fits the closest matches.
- **Navigation without a route** replaces the map/app box with an explicit
  **destination panel**. Typing a place or address runs live type-ahead search against
  `/api/ar/places` and shows nearby suggestions; choosing one starts routing.
- **Center navigation cue**: a compact, raised chevron dial that rotates toward the
  active route target relative to device heading, with distance and the next maneuver
  ("Bear left", "Sharp left", etc.). It updates when orientation or location changes.
- **Bottom-left compass** with rotating dial, needle, numeric heading and cardinal
  readout; supports device orientation, phone sensors, and manual aim.
- **Chin camera / visual-source dropup**: a centered, upward-opening AR-styled picker
  for "Completely transparent (smart glasses)", connected webcams, and the paired
  phone. It drives the existing hardware stream logic while replacing the native
  select visually.
- **PC Applications dock** inside the map/app box to browse and launch installed apps
  from the AR view.
- **Voice input**: hold the mic in the AR chat to record; audio is sent to
  `/api/ar/voice` (Groq Whisper) and routed through the AR command brain, with browser
  speech-recognition fallback.
- **Phone pairing modal** with QR code, link copy, connection status, regenerate and
  disconnect controls.

### 🧭 AR backend (`/api/ar`)
- **`GET /api/ar/location`** — returns the current/fallback device location;
  **`GET /api/ar/geo-ip`** — coarse IP-based location fallback via multiple providers.
- **`GET /api/ar/places`** — nearby place search ordered by real distance. Uses
  category-aware Nominatim/Overpass queries plus Photon and MapTiler, deduplicates
  and merges results, and caches by query/rounded location. Handles named places,
  addresses and category keywords (coffee, fuel, pharmacy, supermarkets, etc.).
- **`GET /api/ar/directions`** — bicycle routing through OSRM with decoded polyline,
  distance, duration and turn-by-turn maneuver steps with human-readable instructions.
- **`POST /api/ar/command`** — OpenCode-backed AR command interpreter. It receives the
  live AR state (location, clock, nearby places, active route, **active box mode**,
  loaded visual and existing visuals list), merges bounded recent conversation history
  per session, and classifies into `navigate`, `eta`, `search`, `cancel`, `recenter`,
  `visual`, `mode`, `pc` or `chat`. Navigation/search intents are resolved against
  the current result list (including ordinal references like "the second cafe");
  `visual` queues a Vega create/edit/load job for the AR box; `mode` switches the
  multipurpose box between map, app and visual without regenerating anything; `pc`
  and `chat` hand off to the same PIXI agent/manager/worker pipeline as the main app.
  Every reply carries a `mode` flag (`map`, `app`, `visual`, or `current`) decided by
  the brain — no keyword or hotword matching.
- **`POST /api/ar/voice`** — audio upload transcription (Groq Whisper) that feeds the
  command brain.
- **Phone hardware relay** — a local-network WebSocket server (default port `8767`)
  with pairing sessions (`POST /api/ar/mobile/session`, `GET /api/ar/mobile/status`,
  `POST /api/ar/mobile/disconnect`), QR/mobile page, sensor streaming (location,
  compass, camera frames) and live status broadcast to the desktop UI. Nothing leaves
  the local network.
- **Shared WebSocket integration** — phone events (`ar.mobile.status`,
  `ar.mobile.sensor`) flow into the AR UI through PIXI's existing event socket, and AR
  routing is mounted on the main FastAPI app.

### 🪟 Embedded app box enhancements
- **Consistent native clipping in all modes** — apps opened in New mode, Character
  Workspace (`#ws-floor`), and AR mode (`#ar-map-card`) all use the same native
  `SetParent` + window-region clipping path, clipped to the rendered application
  viewport in that mode. The AR DWM-thumbnail preview was removed because it created
  a second popup/source window and broke clicking; AR now embeds the real application
  window directly inside the box like the main application.
- The Electron IPC payload still forwards `thumbnail` and `scale` for compatibility,
  but the UI always requests normal embedding (`thumbnail: false`, `scale: 1`).
- **Character Workspace clipping** — in Character Workspace mode, opened applications are
  mounted and clipped inside the rendered office floor (`#ws-floor`) with the same
  rounded clipping area as the characters, and are re-mounted automatically if the
  office scene is re-rendered.
- Non-AR embedding, native clipping, UWP/MSIX fallback and automation app-opening keep
  using the existing `SetParent`/window-region path.

### 🎨 AR box modes, in-box visuals & Vega reliability
- **Multipurpose AR box with three explicit modes** — `map`, `app` (clipped/embedded
  application), and `visual` (Three.js scene). Visuals now render directly inside
  `#ar-map-card` with a title bar and a back-to-map button, instead of only in the hub
  panel. Switching modes hides the other surfaces without throwing away state: the map
  stays live, the loaded visual iframe is reused, and the last clipped app can be
  re-shown.
- **Mode-aware AR brain** — the AR context now sends `box_mode`, `active_visual`, and
  the existing `visuals` list. The OpenCode command brain decides the mode each turn
  and returns `mode` (`map|app|visual|current`) plus `visual_action`
  (`new|edit|load`), `visual_id`, and `visual_prompt` for visual requests. The prompt
  explicitly tells the brain to touch only the active/relevant mode so it does not
  waste resources refreshing or regenerating unrelated content. No hotwords or
  keyword matching are used.
- **Visual load without regeneration** — the Vega planner now understands a `load`
  action that returns an existing gallery visual unchanged; `edit` updates it and
  `new` creates a fresh scene. AR visual jobs reuse the shared gallery worker
  (`_run_visual_generation` / `enqueue_visual_job`) and poll `/api/visual/status`, so
  results are saved in the gallery and shown in the AR box when ready.
- **Vega pipeline reliability fix** — `_visual_attempt` previously never wrote or
  closed stdin after the switch to piped prompts, so OpenCode blocked until timeout.
  Prompts are now delivered through a background `proc.communicate(input=...)` task
  while the output file is polled. Generation uses a bounded budget (100s per model
  attempt, 300s overall) and the UI polls for up to 420s with elapsed-time progress,
  so failures return a real error instead of hanging silently.

### 🔁 Carried forward from Version 4.1.0
- **Freefall desktop automation** — PC-control tasks open the target app from the
  ribbon and run [Freefall](https://github.com/walidboulanouar/freefall) (MIT) inside
  that app window, with mouse/keyboard clamped to the window. Agent S3 stays as a
  legacy fallback.
- **Manager shares teammate outputs** — worker task outputs are stored as `team` turns
  in manager context and labelled **Teammate task output** for follow-ups.
- **Session-per-character brains** — isolated OpenCode sessions for decider, visual,
  manager director, and every character worker, each with generated `rules.md` and
  `context.md`.
- **Managed app ribbon & embedding** — curated app list, half-screen world morph,
  native window clipping, maximize/close toolbar and UWP fallback.
- **Weather resilience** — main-process IP geolocation fallback with cached
  temperature for the topbar widget.
- **Lean model handling** — no startup/background pings; the active model rotates
  only on real failure.
- **WhatsApp `PIXI` group listener** — handles `message_create` for messages sent from
  your linked phone and ignores unrelated groups.

## [4.1.0] - 2026-12-19

Version 4.1.0 moved PIXI into a native Electron desktop shell and gave every role and character an isolated OpenCode brain session.

### Electron desktop app
- Converted the PIXI frontend from a browser page to an Electron desktop window while keeping the local FastAPI backend and existing API/UI behavior.
- Added Electron window lifecycle, preload IPC bridge and desktop startup commands (`npm start`).

### Session-per-character brain architecture
- Every role and every character runs in its own isolated OpenCode session: decider, visual, manager director and one worker session per character.
- Each session receives generated `rules.md` and `context.md` files under `pixi/data/session_context/<session-key>/`.
- The manager delegates action tasks to character workers; per-character task queues prevent two tasks from racing on the same session.

### Embedded app ribbon in "Your World"
- Launching an app from the new application ribbon embeds it inside the world panel, which smoothly morphs to half-screen width while the orb hides and the media player stays visible.
- Embedded windows are clipped to exactly the app box with a native `SetWindowRgn` region, including apps with minimum sizes (Office, Steam, Chromium apps).
- Added maximize/close overlay toolbar; UWP/MSIX apps gracefully fall back to a normal window.
- Cleaned up the ribbon (terminals, command prompts, duplicate Outlook/Skype entries, Spotify, Snipping Tool and other clutter removed).

### Weather widget fixed in the Electron app
- Added main-process geolocation fallback (three IP providers, 1-hour cache) so the topbar weather works when renderer geolocation is unavailable.
- Cached temperature renders at boot and is kept on transient network failures.

### Leaner model handling
- Removed startup/background model pings and pre-warming; the active OpenCode model only rolls to the next model in the chain on a real failure.

### WhatsApp group listener fixed
- The bridge listens on WhatsApp's `message_create` event so messages sent from your linked phone in the `PIXI` group are handled (`fromMe` messages never fire `message`).
- PIXI's own replies remain filtered out, and ignored group names are logged once to make misnamed groups easy to spot.

## [4.0.0] - 2026-12-17

Version 4.0.0 introduced whole-PC control through Freefall, a WhatsApp `PIXI` group listener, expanded local user data and new branding.

### Freefall whole-PC control
- Wired Freefall (vendored under `pixi/freefall_runtime/`) end-to-end with `/api/control/start`, `/api/control/stop` and `/api/control/state`.
- PC tasks asked in chat are auto-routed to Freefall and shown in the PIXI task panel.
- Added a native Windows overlay while Freefall controls the PC: a slowly breathing screen border and a Freefall-style "Drop" cursor tracking the pointer. The overlay is transparent, click-through, topmost, no-activate and excluded from screen capture.

### WhatsApp "PIXI" group listener
- Added a background worker that monitors only the WhatsApp group named `PIXI`.
- Messages sent to the group are treated as PIXI inputs and PIXI replies back into the same group; PIXI's own messages are never treated as input.
- Added `GET /api/whatsapp/status`; the worker starts automatically with `run.cmd` and server startup.

### WhatsApp contact number
- `WHATSAPP_NUMBER` is saved in `pixi/.env` for PIXI updates.

### User data in SQLite (`pixi/data/pixi.db`)
- Added user profile, character perceptions, relationships and user memories tables with matching APIs: `/api/user/profile`, `/api/user/perceptions`, `/api/user/relationships` and `/api/user/memories`.
- Existing `memories`, `turns`, `sessions`, `personas`, `tool_runs` and `approvals` tables remained unchanged.

### Branding
- Added favicon, Apple Touch icon and PIXI logo (`pixi_profile.png`), plus `.env.example` updates and `.gitignore` cleanup.

## [3.2.1] - 2026-12-16

- Renamed `SETUP.md` to `README.md` so the setup guide is available at the repository root.
- Removed the standalone `space-shuttle.html` demo from the repository.

## [3.2.0] - 2026-12-16

- **System Monitor:** per-character periodic background checks (`monitor_enabled`, `monitor_interval_min`, `monitor_prompt`, `monitor_last_run`) that alert the manager only on critical findings, with signature-based deduplication, `POST /api/monitor/ignore`, startup loop and settings UI controls.
- **Character creation:** explicit user appearance details (`looks`, hair style, outfit, accessory, color, gender, voice) are preserved instead of being overridden by AI enrichment.
- **OpenCode fallback chain:** added up to three rounds through the ordered model chain, clearing cooldowns after a full exhausted pass and retrying silently when a free-tier session quota runs out.
- Added Sentinel character avatar assets and refreshed the UI with orb status/subtext and character navigation arrows.
- Added the PIXI setup guide (`SETUP.md`).

## [3.1.0] - 2026-12-15

Version 3.1.0 expanded PIXI into a multi-character workspace with dedicated visual and task-management features.

- **Character Workspace:** classic mode became an animated office scene with a live world globe (`pixi/static/world-globe.js`).
- **Manager and workers:** selectable manager persona, director decisions (reply vs assign), per-character task queues, `GET /api/tasks` and a task panel in the UI.
- **Visual Hub:** added the Vega visual artist persona, persisted visual gallery manifest, selection/editing of existing visuals, async visual worker and `GET /api/visual/list`.
- **Character creation:** create characters from a photo (`POST /api/characters/photo`), delete captured reference photos, character gender and skillset fields.
- **Voices:** local SAPI voice enumeration and WAV rendering (`GET /api/voices`).
- **World data:** added `GET /api/world/gmail`, `GET /api/world/calendar` and `GET /api/world/system` with cached system refreshes and human-readable durations.
- **Branding assets:** added Vega avatar and pose artwork plus custom avatar assets.

## [2.0.0] - 2026-12-15

Version 2.0.0 added Google account integration, a visual sandbox and background OpenCode jobs.

### Google integration
- Added Google OAuth connect/callback/disconnect/status endpoints, Gmail and Calendar endpoints, and local credential storage.
- Added guided Google setup scripts under `pixi/scripts/google_setup/` plus `connect_google.py`, with onboarding and settings UI controls.
- Gmail/Calendar context is fetched only when relevant to keep chat fast.

### Visual sandbox
- Added a dedicated OpenCode visual session that generates and edits self-contained Three.js HTML in the visual hub.
- Added discard/reset behavior and async visual job status (`GET /api/visual/status`), polling a temporary `visual.html` output.

### Routing and background jobs
- Added `POST /api/route` with a deterministic/LLM decider classifying messages between visual generation and normal chat.
- Added the `run_opencode` background job tool for longer coding/PC tasks, broadcasting `opencode.done` with output, timing and timeout handling.

### AI engine settings
- Switched the default OpenAI-compatible provider to Groq (`GROQ_*`) with xAI/Grok variables kept as fallbacks, and configurable `OPENCODE_MODEL`.
- Added setup docs updates and example environment variables.

## [1.0.1] - 2026-12-14

- Added gender/pronouns support throughout onboarding and settings: Male (`he/him`), Female (`she/her`) and Prefer not to say (`they/them`).
- Persisted the choice as `user_gender` and injected the matching pronouns into the system prompt.
- Updated onboarding summary, settings UI and state loading with the new gender field.

## [1.0.0] - 2026-12-14

First Semantic Versioning release of PIXI (renamed from Aura): a local-first AI desktop companion for Windows.

### Core companion
- FastAPI backend bound to `127.0.0.1:8765` with a no-build single-page UI and WebSocket event stream.
- Multi-character personas (Pixi, Atlas, Nova, Kai, Mira and custom characters) with per-character memories, prompts, languages, accents and avatars.
- First-run onboarding wizard covering name/language, character setup, optional face enrollment, optional voice profile, privacy lock and fallback PIN.
- Optional privacy lock screen with PIN, face unlock (YuNet/SFace ONNX) and speaker verification (MFCC + GMM voiceprints).

### Brain, mood and tools
- xAI Grok OpenAI-compatible brain with model fallback and a deterministic offline handler when no key is configured; OpenCode CLI integration for longer coding/PC tasks.
- Mood and tone analysis for text and voice (VADER + multilingual lexicon for English/Hindi/Urdu/Roman script plus acoustic prosody) driving mood-aware responses and TTS.
- Real Windows tools: open apps/URLs/folders, PowerShell, file operations, screenshots, keyboard input and system information, routed through allow/ask/deny approvals with hard-deny safety rules.
- SQLite memory with FTS5 search, history compression (`chunk_memory`), world daily briefing, skills list, awareness telemetry, visual hub and browser-based speech-to-text/TTS.

### API surface
- Added onboarding, profile, voice, face, personas, chat, history, unlock, world, skills, visual, awareness, memory, tool runs, approvals, settings, screenshot and WebSocket endpoints.
