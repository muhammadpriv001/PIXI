<p align="center">
  <img src="pixi/static/pixi_profile.png" alt="PIXI" width="140" />
</p>

<h1 align="center">PIXI — Personal Interactive eXpression Interpreter</h1>

<p align="center">
  A local-first AI desktop companion for Windows with multi-character brains,<br/>
  a real desktop app ribbon, whole-PC control, voice, and WhatsApp.
</p>

<p align="center">
  <img alt="Version" src="https://img.shields.io/badge/version-5.2.5-6366f1" />
  <img alt="Platform" src="https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0ea5e9" />
  <img alt="Backend" src="https://img.shields.io/badge/backend-FastAPI-009688" />
  <img alt="Desktop" src="https://img.shields.io/badge/desktop-Electron-47848f" />
  <img alt="Brain" src="https://img.shields.io/badge/brain-OpenCode%20CLI-111827" />
  <img alt="License" src="https://img.shields.io/badge/license-MIT-green" />
</p>

<details><summary>🤖 Jarvis-inspired upgrades (independent reimplementation)</summary>

PIXI Version 5.1.0 incorporates several design ideas from [Jarvis](https://github.com/EricTechPro/jarvis) by EricTechPro (AGPL-3.0-only), reimplemented clean-room for the MIT-licensed PIXI project. No Jarvis source code was copied.

**Adopted ideas and locations:**

| Jarvis feature | PIXI implementation | Module |
|---|---|---|
| Centralized safety policy (allow/ask/deny) | `pixi/app/policy.py` — `Decision`, `check_read`, `check_write`, `classify_command`, `check_url`, `check_fetch`, `redact` | `policy.py` |
| Screenshot grounding & loop guard | `pixi/app/automation.py` — `ShotMap`, `shot_map`, `shot_units`, `shot_fits`, `to_screen`, `LoopGuard`, `PlanGuard`, `hands_off_apps` | `automation.py` |
| Second-brain notes vault | `pixi/app/secondbrain.py` — locations (`_raw`, `_context`, `_research`, `projects`, `.agents`), `AGENTS.md`/`CLAUDE.md` rules, read-only `_raw` | `secondbrain.py` |
| Persistent scheduled/background jobs | `pixi/app/jobs.py` — SQLite storage, due/catch-up scheduler, per-job artifact folder (JSON + Markdown), `run_due` | `jobs.py` |
| Constrained ink / walkthrough overlay | `pixi/app/ink.py` + `pixi/static/ink.js` — validated draw actions (`point`, `arrow`, `rect`, `label`, `card`, `list`, `table`, `timeline`, `flow`), walkthrough navigation | `ink.py`, `ink.js` |
| Spoken-prose filtering & sentence segmentation | `pixi/app/speech.py` — `prose()`, `split_sentences()`, `beats()`, `chunks()`, filler beats for TTS | `speech.py` |
| Per-job model profiles + local models | `pixi/app/model_profiles.py` — profiles (`main`, `coding`, `background`, `vision`, `fast`, `local`), Ollama/LM Studio probing | `model_profiles.py` |
| Redacted diagnostics export | `pixi/app/diagnostics.py` — `collect()`, `export_markdown()`, `save_export()`; never leaks keys/tokens/PINs | `diagnostics.py` |
| Safe local skills from notes vault | `pixi/app/extensions.py` — skills from `.agents/skills` and `pixi/skills/`, screened by `policy.check_skill` | `extensions.py` |
| Safe local MCP client | `pixi/app/mcp.py` — opt-in servers, `check_mcp_server` + `check_mcp_call` validation, stdio/HTTP JSON-RPC | `mcp.py` |

**Design decisions:**
- All modules are **independent Python packages**; zero Jarvis source code was copied.
- AGPL-3.0-only Jarvis license vs PIXI MIT license means ideas were adopted by **clean-room implementation only**.
- PIXI's stronger areas (multi-character brains, manager/workers, WhatsApp, Spotify, AR, native app embedding, OpenCode model chain, no-keyword routing, SQLite memory, MIT license) are preserved.
- Each module integrates via existing PIXI flows (`tools.py`, `freefall.py`, `agent.py`, `main.py`) without wholesale architecture changes.

</details>

---

## Table of Contents

1. [What is PIXI?](#what-is-pixi)
2. [What's new in Version 5.2.5](#whats-new-in-version-525)
3. [What's new in Version 5.2.4](#whats-new-in-version-524)
4. [What's new in Version 5.2.3](#whats-new-in-version-523)
5. [What's new in Version 5.2.2](#whats-new-in-version-522)
6. [What's new in Version 5.2.1](#whats-new-in-version-521)
7. [What's new in Version 5.2.0](#whats-new-in-version-520)
8. [What's new in Version 5.0.0](#whats-new-in-version-500)
9. [The PIXI brain – how it thinks](#the-pixi-brain--how-it-thinks)
10. [Sessions – one independent brain per role and character](#sessions--one-independent-brain-per-role-and-character)
11. [How a message flows end-to-end](#how-a-message-flows-end-to-end)
12. [Features](#features)
13. [AR / VR HUD mode](#ar--vr-hud-mode)
14. [Desktop automation with Freefall](#desktop-automation-with-freefall)
15. [Install & run on Windows](#install--run-on-windows)
16. [Configuration](#configuration)
17. [First run](#first-run)
18. [Useful commands](#useful-commands)
19. [Troubleshooting](#troubleshooting)
20. [Project layout](#project-layout)
21. [Version](#version)

---

## What is PIXI?

PIXI is a desktop AI companion that lives on your Windows PC. It is not a chat window
with one assistant behind it — it is a small **team of characters** with a shared
routing brain, a manager, and isolated worker brains.

- **Local-first.** Your database, memories, uploads, voice/face data, screenshots and
  `.env` stay on your machine and are git-ignored.
- **Multiple characters, multiple brains.** Each character (Pixi, Atlas, Nova, Mira,
  Vega, or any character you create) has its own art, voice, persona, memory — and its
  own persistent OpenCode session.
- **A routing decider backed by an orchestrator.** A lightweight central orchestrator
  (`pixi/app/orchestrator.py`) classifies every input (WhatsApp, Spotify, PC control,
  research, tasks, chat, visual) before anything runs. Heuristic rules resolve clear
  requests first; the LLM decider brain is only invoked when the heuristic is
  uncertain, preserving existing OpenCode session behavior.
- **Manager that shares teammate results.** Manager character decides whether to reply
  itself or hand an action task to the best available character worker. Every worker's
  task output is shown to you and saved into the manager's shared context as a teammate
  result, so follow-ups like "summarize what Atlas found" work naturally.
- **Real desktop presence.** The Electron shell opens inside a native Windows window,
  embeds launched apps inside the "Your World" panel, and drives the PC with
  [Freefall](https://github.com/walidboulanouar/freefall) (MIT) — desktop automation
  created by the Freefall authors and contributors. Agent S3 remains as a legacy
  fallback when Freefall is unavailable.
- **Multiple input channels.** The PIXI UI, voice, and the WhatsApp group named
  `PIXI` all feed the same brain.

---

## What's new in Version 5.2.5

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

---

## What's new in Version 5.2.4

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

---

## What's new in Version 5.2.3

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

---

## What's new in Version 5.2.2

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

---

## What's new in Version 5.2.1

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

---

## What's new in Version 5.2.0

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
- Preserves the existing free **Google Web Speech** integration in `stt.py`
- Preserves the existing free **Google Web Speech** integration in `speech.py / voice_dsp.py   - TTS orchestration/profiles/cache + universal local pitch/tone DSP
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

---

## What's new in Version 5.0.0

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

---

## The PIXI brain — how it thinks

PIXI is a **routing brain** in front of a **manager** in front of a **team of isolated
character brains**. Nothing reaches a character directly except chat addressed to that
character; action work always flows through the manager.

### Brain topology

```mermaid
flowchart TD
    classDef user fill:#0ea5e9,stroke:#0369a1,color:#ffffff,stroke-width:2px
    classDef gateway fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e
    classDef brain fill:#ede9fe,stroke:#7c3aed,color:#3b0764,stroke-width:2px
    classDef manager fill:#fef3c7,stroke:#d97706,color:#78350f,stroke-width:2px
    classDef branch fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef worker fill:#f0fdf4,stroke:#22c55e,color:#14532d
    classDef direct fill:#fce7f3,stroke:#db2777,color:#831843
    classDef reply fill:#f1f5f9,stroke:#64748b,color:#0f172a

    U(["👤 User<br/>PIXI UI · voice · WhatsApp group 'PIXI'"]):::user
    GW["Input Gateway<br/>/api/route → /api/chat · WhatsApp WS"]:::gateway
    DEC["🧭 Decider Brain<br/>OpenCode session · decider<br/>one-word intent classification"]:::brain

    U --> GW --> DEC

    DEC -->|"WHATSAPP"| WA["WhatsApp bridge<br/>whatsapp-web.js ↔ WebSocket"]:::direct
    DEC -->|"SPOTIFY"| SP["Spotify Web API"]:::direct
    DEC -->|"VISUAL"| VIS["🎨 Visual Session<br/>generates interactive HTML"]:::direct
    DEC -->|"CHAT · TASK · PC_CONTROL"| MGR

    subgraph MGMT["Manager layer"]
        MGR["🧠 Manager Character<br/>own Director session<br/>decides: reply or assign"]:::manager
        ROUTER{{"Task router<br/>pick best free worker<br/>by skillset + availability"}}:::brain
        MGR --> ROUTER
    end

    MGR -->|"plain chat / question"| REPLY["Reply in manager persona"]:::reply

    subgraph BRANCHES["Character branches — each branch has its own persistent OpenCode session and worker lane"]
        direction LR
        subgraph B1["Branch · Pixi"]
            S1["session: character:pixi"]:::branch --> W1["Worker lane<br/>1 active task + queue"]:::worker
        end
        subgraph B2["Branch · Atlas"]
            S2["session: character:atlas"]:::branch --> W2["Worker lane<br/>1 active task + queue"]:::worker
        end
        subgraph B3["Branch · Nova"]
            S3["session: character:nova"]:::branch --> W3["Worker lane<br/>1 active task + queue"]:::worker
        end
        subgraph B4["Branch · …more characters"]
            S4["session: character:&lt;id&gt;"]:::branch --> W4["Worker lane<br/>1 active task + queue"]:::worker
        end
    end

    ROUTER --> S1
    ROUTER --> S2
    ROUTER --> S3
    ROUTER --> S4

    W1 --> RT["Worker runtime<br/>OpenCode tools · Spotify · WhatsApp · Freefall desktop control (Agent S3 legacy fallback)"]:::gateway
    W2 --> RT
    W3 --> RT
    W4 --> RT
    RT --> OUT["Task progress + final result<br/>streamed to the PIXI UI<br/>and shared with the manager as teammate context"]:::reply
```

### At a glance

```text
User (UI · voice · WhatsApp "PIXI" group)
 │
 ▼
Decider Brain ── OpenCode session: decider
 │   classifies: WHATSAPP · SPOTIFY · PC_CONTROL · TASK · CHAT · VISUAL
 │
 ├── WHATSAPP    ──▶ WhatsApp bridge (direct, no GUI control)
 ├── SPOTIFY     ──▶ Spotify Web API (direct, no GUI control)
 ├── VISUAL      ──▶ Visual session (Vega)
 └── CHAT/TASK/PC_CONTROL
          │
          ▼
     Manager Character ── own Director session
          │   decides: reply in persona, or assign to a teammate
          │
          ├── reply ──▶ user
          └── assign ──▶ choose free worker by skillset
                              │
                              ▼
              Character branch (its own session)
                 Pixi · Atlas · Nova · <your characters>
                              │
                              ▼
                    Worker lane: one active task + queue
                              │
                              ▼
                OpenCode tools · Freefall desktop control · WhatsApp · Spotify
```

### The rules of the brain

| Rule | What it means in code |
| --- | --- |
| **The decider only classifies.** | `agent.decide_route(text)` delegates to `orchestrator.route_request()`, which resolves clear inputs heuristically using the hard-coded `_DECIDER_RULES` + `_PIXI_CONNECTIONS` and returns one of `whatsapp`, `spotify`, `pc_control`, `task`, `chat`, `visual`; the existing LLM decider is used only when the heuristic is uncertain. |
| **The orchestrator plans and verifies.** | `orchestrator.py` classifies structured categories, gathers context, detects clarification/approval needs, builds an explicit plan, selects a reasoning tier, dispatches to specialists and verifies the result before marking a task `completed`. Task state is persisted locally in `orchestrator_tasks` (last 200 snapshots restored at startup). |
| **Nothing is claimed without verification.** | Tasks move through `received → planning → awaiting_confirmation → running → verifying → completed` (or `failed` / `cancelled`); `verify_outcome()` must pass before completion, and cancellations never report success. |
| **Direct channels stay direct.** | WhatsApp and Spotify commands are handled by their bridges/APIs — never through screen control. |
| **Only the manager delegates.** | `agent.respond()` checks `is_manager(main)`. Other characters simply reply in their own persona and session. |
| **The manager does not do delegated work.** | The Director prompt (`_director_decide`) returns `{action, target, task, reply}`. For `assign`, the manager picks a teammate and enqueues the task. |
| **One worker lane per character.** | `_CHAR_BUSY[pid]` claims a character immediately; concurrent assignments go to `_CHAR_QUEUES[pid]` so two tasks never race on the same session. |
| **Workers report back.** | `_run_character_task` streams steps/progress through `_task_heartbeat` and returns a final reply; the result is shown in the PIXI task panel. |
| **Task outputs are shared with the manager.** | `_record_team_result` stores each worker's task output as a `team` turn in the manager's history; `_manager_team_context` injects recent teammate outputs into the director and manager reply prompts as **Teammate task output**. |
| **Desktop tasks use Freefall first.** | PC-control tasks open the target app from the ribbon, then run Freefall inside that app window; Agent S3 is only a legacy fallback when Freefall is unavailable. |
| **Sessions are isolated.** | Every role uses a different OpenCode session key and its own `rules.md` / `context.md` folder. |

---

## Sessions — one independent brain per role and character

The word "session" in PIXI has two layers:

1. **Conversation sessions (SQLite)** — per-character transcript history and memories
   in `pixi/data/pixi.db` (`sessions`, `turns`, `memories` tables, keyed by
   `persona_id`).
2. **OpenCode brain sessions** — a real OpenCode CLI session ID for every role and
   every character. These are stored in the `settings` table and never shared.

### Session map

```mermaid
flowchart LR
    classDef sess fill:#ede9fe,stroke:#7c3aed,color:#3b0764
    classDef file fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e
    classDef db fill:#fef3c7,stroke:#d97706,color:#78350f

    subgraph OC["OpenCode CLI — isolated brain sessions"]
        D["decider<br/>routing"]:::sess
        V["visual<br/>Vega HTML"]:::sess
        DIR["director:&lt;manager id&gt;<br/>manager's decision session"]:::sess
        CH["character:&lt;id&gt;<br/>one per character"]:::sess
    end

    subgraph FILES["pixi/data/session_context/&lt;key&gt;/"]
        R["rules.md<br/>role + rules"]:::file
        X["context.md<br/>prior conversation digest"]:::file
    end

    subgraph DB["pixi/data/pixi.db (SQLite)"]
        SET["settings<br/>opencode session IDs"]:::db
        TR["sessions + turns<br/>per-persona transcript"]:::db
        MEM["memories<br/>per-persona long-term"]:::db
    end

    D -. "injected" .-> FILES
    V -. "injected" .-> FILES
    DIR -. "injected" .-> FILES
    CH -. "injected" .-> FILES
    OC -->|"session IDs persisted"| SET
    CH -->|"chat history"| TR
    CH -->|"remembered facts"| MEM
```

### Session keys and storage

| Brain role | Who uses it | Setting key (stored in `settings`) | Session context folder |
| --- | --- | --- | --- |
| **Decider** | Every incoming message, before routing | `opencode_decider_session_id` | `data/session_context/decider/` |
| **Visual** | Visual generation requests (Vega) | `opencode_visual_session_id` | `data/session_context/visual/` |
| **Director** | The manager character when deciding reply vs. assign | `opencode_director_session_<persona_id>` | `data/session_context/director_<persona_id>/` |
| **Character** | One per character when replying or working a task | `opencode_session_<persona_id>` | `data/session_context/character_<persona_id>/` |

Every folder holds two generated markdown files:

- `rules.md` — the role, boundaries, and hard-coded connections for that session.
- `context.md` — a compact digest of prior conversation for that persona (the
  decider, director, and visual sessions start fresh; they rely on their rules and
  runtime roster instead of old chat).

### How the sessions connect

```text
                       ┌──────────────────────────────┐
                       │  decider  (routing only)     │
                       │  returns one route word      │
                       └──────────────┬───────────────┘
                                      │ route hint
                                      ▼
   WhatsApp / Spotify / Visual ◀── direct handlers
                                      │
                                      ▼
                    ┌──────────────────────────────────┐
                    │  director:<manager id>           │
                    │  receives manager persona +      │
                    │  live team roster (busy/free)    │
                    └───────┬──────────────────┬───────┘
                            │ reply            │ assign
                            ▼                  ▼
                         user          ┌─────────────────────────────┐
                                       │ character:<worker id>       │
                                       │ receives task + requester + │
                                       │ its own rules/context files │
                                       └──────────────┬──────────────┘
                                                      │
                                                      ▼
                                       tool run → progress → final reply
```

The connections are deliberately one-way:

- The **decider never executes** and never knows character chat history.
- The **director only plans** — `reply` or `assign` — and sees the roster
  (id, name, role, busy, skillset) but not the workers' private sessions.
- Each **character worker only sees its own session** plus the assigned task and
  who requested it. That is what keeps characters in character and prevents
  cross-talk between branches.
- When a worker finishes, its task output is copied into the **manager's** shared
  history as a `team` turn (not into the worker's private rules), so the manager can
  answer follow-ups about what a teammate did.

### Resetting sessions

- Updating a character's persona/voice/art clears that character's session IDs so
  the next run starts fresh with new `rules.md` / `context.md`.
- Changing `_DECIDER_RULES` / `_PIXI_CONNECTIONS` bumps `_DECIDER_RULES_VERSION`,
  which drops the stored decider session and re-primes it with the new brain.
- `agent.refresh_opencode_sessions()` rebuilds every session's context files and
  clears all stored OpenCode session IDs.

---

## How a message flows end-to-end

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant UI as PIXI UI / WhatsApp
    participant D as Decider / Orchestrator
    participant Direct as Direct handler
    participant M as Manager (Director session)
    participant W as Character worker (own session)
    participant DB as SQLite memory

    rect rgb(224, 242, 254)
        Note over U,Direct: Example 1 — "Tell Ali I'll be late"
        U->>UI: message
        UI->>D: POST /api/route
        D->>D: classify + plan (heuristic, LLM fallback if uncertain)
        D-->>UI: WHATSAPP + orchestrator metadata
        UI->>Direct: route = whatsapp
        Direct-->>U: sent via WhatsApp bridge + reply
    end

    rect rgb(237, 233, 254)
        Note over U,W: Example 2 — "Research this and write a summary"
        U->>UI: message
        UI->>D: POST /api/route
        D->>D: classify + plan + verify result lifecycle
        D-->>UI: TASK
        UI->>M: POST /api/chat (route = task)
        M->>DB: load manager persona + director context
        M->>M: decide reply or assign
        M->>W: enqueue task (free worker, otherwise queue)
        W->>DB: load worker persona + session context
        W->>W: perform task with tools
        W-->>UI: live progress steps
        W-->>UI: final reply in character voice
        W->>M: store output as shared teammate context
    end

    rect rgb(220, 252, 231)
        Note over U,W: Example 3 — PC control ("Open Calculator and calculate 1 + 1")
        U->>UI: message
        UI->>D: POST /api/route
        D->>D: classify + plan + verify result lifecycle
        D-->>UI: PC_CONTROL
        UI->>M: POST /api/chat (route = pc_control)
        M->>W: assign to best free worker
        W->>UI: open Calculator from applicationRibbon
        UI-->>W: app box embedded (or standalone fallback) + window bounds
        W->>W: Freefall drives mouse + keyboard inside app window
        W-->>UI: progress overlay + result
        W->>M: store output as shared teammate context
    end
```

> **WhatsApp input:** messages in the WhatsApp group named `PIXI` arrive through the
> Node bridge (`whatsapp-web.js` → WebSocket → PIXI). The PIXI group is a full input
> channel: the decider runs inside the WhatsApp pipeline too, so a WhatsApp message
> can itself be a WhatsApp send, a Spotify command, a PC task, a visual request, or
> chat. A short acknowledgement is sent first, then the final reply.

---

## Features

| Area | What you get |
| --- | --- |
| **Characters** | Create characters from a brief or a photo; each gets generated poses, profile art, voice, greeting lines, mood-aware replies, and its own session. |
| **Decider routing & orchestration** | Six public routes (`whatsapp`, `spotify`, `pc_control`, `task`, `chat`, `visual`) with heuristic-first classification, LLM decider fallback, structured categories, explicit plans, reasoning-tier selection, approval/clarification handling, persisted local task lifecycle tracking (SQLite `orchestrator_tasks`), result verification and cancellation. |
| **Long-term memory** | Five categories, provenance/quality controls, hybrid FTS5 + local embedding retrieval (optional Sentence Transformers, built-in offline hashing fallback), duplicate/contradiction handling with preserved history, prospective intentions, compact prompt context and a memory panel with filters/archive/importance/reindex controls. |
| **Proactive monitoring** | Deterministic background checks for calendar events, overdue intentions, failed background tasks, low battery/disk, local Git projects (dirty/unpushed/behind/conflicts with optional bounded fetch) and GitHub issues/PR reviews/failed workflows; persistent deduplicated notifications with quiet hours, priorities, acknowledge/dismiss, startup briefing integration, autonomy levels 1-3 and explicitly allow-listed tool-safe automation. |
| **Manager & workers** | Manager character delegates action tasks to the most suitable free teammate; per-character task queues with live progress in the UI. Worker outputs are shown to the user and recorded in the manager's shared `team` context so follow-ups keep the teammate's result. |
| **App ribbon & embedding** | Launch desktop apps directly inside the "Your World" app box (New mode), the rendered office floor (Character Workspace), or the AR map card; smooth morph to half-screen width, native window clipping, maximize/close controls, UWP fallback, and a curated app list. Automation opens apps from their ribbon entry, embeds them in the active mode's app area when possible, and clamps Freefall input to the rendered app-area bounds in all three modes. |
| **Whole-PC control** | [Freefall](https://github.com/walidboulanouar/freefall) (MIT, by the Freefall authors and contributors) drives mouse and keyboard inside the opened app window only, with a breathing screen border + Drop cursor overlay. Agent S3 is a legacy fallback when Freefall is unavailable. |
| **Action safety, verification & audit** | Allow/ask/deny policy with explicit risk categories (`read_only`, `reversible`, `destructive`, `security_sensitive`, `financial_external`, `system_modification`), independent post-action verification (success is never reported without verified evidence), fingerprint-bound single-use expiring approvals with PIN/typed-phrase confirmation for high-risk actions, redacted SQLite audit trail (schema v4), and voice replay rejection. |
| **AR / VR HUD** | Full-window camera-backed AR cockpit with HUD frame, section menu, clock/weather, route metrics, chat panel with clickable location pills, zoomed map search, destination type-ahead, center navigation cue, compass, chin camera dropup, PC app dock, voice command, and phone sensor/camera pairing. The bottom-right box is multipurpose with three brain-selected modes: map, clipped app, and in-box Three.js visual. |
| **AR navigation backend** | Distance-ordered nearby search (Photon, MapTiler, Nominatim, Overpass), OSRM bicycle routing with turn steps, IP location fallback, mode-aware OpenCode command brain with session history and nearby-place resolution, in-box visual create/edit/load jobs, Whisper voice transcription, and a local LAN phone relay on port `8767`. |
| **Embedded app clipping** | Every mode (New, Character Workspace, AR) embeds apps with native `SetParent` window clipping inside that mode's rendered application area; AR no longer uses a separate DWM thumbnail/source window. |
| **WhatsApp** | Listen to the `PIXI` group, send messages/contacts, schedule messages, and receive replies back in the group. |
| **Spotify** | Playback, playlists, loop/shuffle and implicit music commands via the Spotify Web API. |
| **Visuals** | Vega generates, edits and loads interactive HTML visuals in a dedicated visual session. Visuals appear both in the hub panel and inside the AR box, with bounded model timeouts and elapsed progress instead of silent hangs. |
| **Voice & face** | Optional microphone, speaker voiceprint gate, voice mood detection, face enrollment, and character voice shaping (tone/pitch controls, presets, previews, universal local DSP across Edge/Fish/SAPI, and versioned TTS cache migration). |
| **Local data** | SQLite database for personas, turns, memories, schedules, user profile, perceptions and relationships. |

---

## AR / VR HUD mode

Open the **AR** segment in the workspace toolbar to enter the AR view. The view is
designed both for a desktop webcam and for smart glasses or a phone link.

### Layout and controls

| Region | What it does |
| --- | --- |
| **Top-left menu** | Places & Location, Navigation, Map, PC Applications, Connect Mobile Device and gold Exit AR. Tilted, borderless takeoff/takedown styling. |
| **Top-center** | Local time and weather from PIXI's clock/weather data. |
| **Top-right** | Current-section badge (icon + label) and far-right route metrics: distance, ETA, duration, status. |
| **Left chat panel** | Same PIXI/OpenCode brain; full untruncated multi-paragraph replies, history, location pills that focus map pins, text input and hold-to-talk mic. |
| **Bottom-left compass** | Rotating compass dial, needle, heading degrees and cardinal direction driven by device orientation, phone compass or manual aim. |
| **Bottom-center chin** | Upward-opening camera/visual-source dropup: transparent (smart glasses), webcams, or paired phone. |
| **Bottom-right map/app box** | One multipurpose box with three modes: **map** (zoomed map with search, category chips, result markers, route drawing and turn steps, or the destination panel when Navigation is selected without a route), **app** (applications dock / clipped embedded application), and **visual** (interactive Three.js visual with title bar and back-to-map button). |
| **Center** | Compact navigation cue with three chevrons rotating toward the active route target, plus distance and next maneuver. |

### AR brain actions

`POST /api/ar/command` accepts live AR context (location, clock, nearby places,
active route, active box mode `box_mode`, `active_visual`, existing `visuals`, recent
history) and returns one resolved action plus a `mode` flag telling the UI which box
mode should be active after the turn (`map`, `app`, `visual`, or `current`). The brain
decides this from intent and state — there are no hotwords or keyword matching — so it
only updates the mode the request actually needs.

- **`navigate`** — start routing to a place, category, or ordinal/pronoun reference such
  as "take me to the second cafe" or "go there" (map mode).
- **`eta`** — answer distance/time questions for a named or previously listed place
  (map mode).
- **`search`** — find nearby places without starting a route (map mode).
- **`cancel`** — stop the active route (map mode).
- **`recenter`** — recenter the map on the user (map mode).
- **`visual`** — create, edit, or show a Three.js visual in the AR box. The brain also
  returns `visual_action` (`new`, `edit`, or `load`), `visual_id`, and a clean
  `visual_prompt`; `load` shows an existing gallery visual without regenerating it.
- **`mode`** — switch the box to an existing mode without doing new work, e.g. return
  to the map, re-show the clipped app, or bring back the loaded visual.
- **`pc`** — hand off to PIXI's desktop-control pipeline (Freefall/Agent S3); the brain
  can flag `mode: "app"` when the application should be clipped into the AR box.
- **`chat`** — general conversation through the same PIXI agent stack; the box mode is
  left unchanged unless the user explicitly asks to switch.

### Phone hardware link

Choosing **Connect Mobile Device** creates a pairing session and shows a QR code and
LAN URL (`http://<lan-ip>:8767/m?code=...`). The phone page streams GPS, compass
heading and camera frames to the desktop over the local WebSocket relay. If phone
browsers block sensors on plain HTTP, the page offers approximate IP location and a
manual aim dial. Nothing is sent outside your local network.

### Map and data providers

- **Place search:** Photon, MapTiler (optional `MAPTILER_KEY` /
  `NEXT_PUBLIC_MAPTILER_KEY`), Nominatim (rate-limited) and Overpass mirrors.
- **Routing:** OSRM bicycle profile with polyline decoding and maneuver instructions.
- **Basemap tiles:** loaded by the Leaflet map in `ar.js`.
- **Location fallback:** browser geolocation first, then IP-based coarse location.
- **Voice:** `/api/ar/voice` uses the same Groq Whisper credentials as the main app.

### WhatsApp input routing in AR mode

WhatsApp messages from the `PIXI` group follow one routing rule based on whether AR
mode is active:

- **AR mode active** (AR view open, backend flag set via `POST /api/ar/ping`):
  the message is sent through the AR command brain (`ar.execute_command`), the AR
  result is broadcast to the UI as an `ar.external_command` payload, and the
  input plus result are shown in the **AR chatbox** (the AR chat history gets the
  user message, and the command result is applied through `handleCommandResult`).
  The message is **not** mirrored into the main application chat panel, and the
  AR brain's reply is still forwarded to WhatsApp through the bridge.
- **AR mode not active**: the message keeps the normal flow — it is mirrored into
  the main application chat panel (WhatsApp bubble) and routed through the main
  agent pipeline.

AR mode is activated when the UI enters the AR view (`setMode("ar")` pings
`POST /api/ar/ping`, and the AR view re-pings every 60 s while open) and
deactivated when leaving it: switching to the New mode / Character Workspace, or
the AR exit action, calls `POST /api/ar/deactivate` (`deactivate_ar_mode()` in
`pixi/app/ar.py`), so stale activation no longer captures later WhatsApp inputs.

---

## Desktop automation with Freefall

PIXI's PC-control tasks are powered by **[Freefall](https://github.com/walidboulanouar/freefall)**,
an open-source, model-agnostic computer-use agent released under the **MIT License**.
PIXI credits and thanks the **original Freefall creators and contributors** for their
work; Freefall is an upstream project, not a PIXI component.

How PIXI uses Freefall:

1. **Pick and open the app from the ribbon first.** The task text is matched against the
   application ribbon catalogue (stored from the UI in `pixi/data/app_catalog.json`;
   a small LLM fallback helps with ambiguous names). PIXI then asks the Electron UI to
   open that app via the `automation.app.open` WebSocket event and waits for
   `/api/automation/app-ready`.
2. **Embed in the app box when possible.** Embeddable apps open inside the active
   mode's application render area: the "Your World" panel in New mode, the rendered
   office floor in Character Workspace, and the map card in AR mode, using the
   same native `SetParent` + window-region clipping helper. Apps that
   cannot be embedded (for example UWP/MSIX apps) fall back to a standalone window;
   PIXI still learns that window's bounds, HWND and PID from `embed_app.ps1`.
3. **Run Freefall in its own virtualenv.** The runner
   (`pixi/app/freefall_runner.py`) executes inside `pixi/freefall_runtime/.venv`
   against PIXI's loopback OpenAI-compatible planner bridge (`/v1/chat/completions`,
   model `pixi-planner`). Screenshots are capped at 1280 px on the longest edge at
   3 FPS, and Freefall maps screenshot coordinates back to physical pixels.
4. **Constrain input to the rendered app area.** Once the app has opened successfully,
   the UI reports the viewport rectangle converted to screen-physical pixels (using the
   Electron `pixi:content-origin` IPC plus `devicePixelRatio`). Every mouse move, click
   and drag is clamped to that area (or the standalone window bounds) intersected with
   the desktop work area, so automation stays inside the area where the app is actually
   rendered in all three modes and never touches the taskbar or other applications. An
   escaped cursor is pulled back inside the bounds. The opened app is brought to the
   foreground for the task so keyboard input reaches it.
5. **Report the result and share it.** Progress and the final result are streamed to the
   PIXI task panel. Only a Freefall result with status `done` counts as success;
   `max_turns`, `stopped`, `asked` or timeout are reported as failures. Completed or
   failed worker outputs are stored as `team` turns in the manager's context so you can
   ask follow-up questions about them.

If the Freefall runtime is missing or unavailable, PIXI falls back to the legacy
Agent S3 runtime (if installed); otherwise it reports that desktop automation is not
available. The Freefall runtime directory `pixi/freefall_runtime/.venv` is git-ignored.

---

## Install & run on Windows

### 1) What you need

**Required**

1. **Windows 10 or Windows 11**
2. **Python 3.11 or 3.12** (recommended: 3.12) — tick **"Add Python to PATH"** during
   installation. Avoid Python 3.14 for now.
3. **Node.js 20+** (includes npm) — used by the Electron desktop shell and the
   WhatsApp bridge.
4. **OpenCode CLI** — PIXI's AI brain. Install it from <https://opencode.ai>, then
   confirm:
   ```powershell
   opencode --version
   ```
5. **Git** — <https://git-scm.com/downloads>

**Optional**

- **Google Chrome** — used by the WhatsApp bridge for WhatsApp Web.
- **Microphone / webcam** — for voice and face features.
- **WhatsApp account** — for the `PIXI` group input channel.
- **Google account** — optional Gmail/Calendar/Contacts integration.
- **Freefall runtime** — optional desktop-automation engine (installed separately into
  `pixi/freefall_runtime/.venv`; see below). Without it, PIXI falls back to legacy
  Agent S3 if available.

### 2) Get the project

```powershell
git clone https://github.com/muhammadpriv001/PIXI.git
cd PIXI
```

### 3) Easiest way to run (recommended)

1. Open the `pixi` folder.
2. Double-click **`run.cmd`** (or right-click `run.ps1` → *Run with PowerShell*).

On first run it automatically:

- creates a private Python virtual environment in `pixi/.venv`
- installs Python dependencies from `pixi/requirements.txt`
- installs Electron and bridge dependencies with `npm install`
- starts the FastAPI backend (which also supervises the WhatsApp WebSocket bridge)
- opens the PIXI desktop window with Electron

On later runs it starts much faster. To stop PIXI, close the desktop window.

### 4) Manual setup (if you prefer commands)

```powershell
cd pixi

# 1. Python environment
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt

# 2. Desktop + WhatsApp bridge dependencies
npm install

# 3. Backend (serves API + UI on http://127.0.0.1:8765)
python -m uvicorn app.main:app --host 127.0.0.1 --port 8765
```

Then launch the desktop shell in a second terminal:

```powershell
cd pixi
npm start
```

### 5) Optional: Freefall desktop automation runtime

Desktop control uses **[Freefall](https://github.com/walidboulanouar/freefall)** (MIT),
created by the Freefall authors and contributors. PIXI expects it in its own
git-ignored virtualenv so it does not share dependencies with the PIXI backend:

```powershell
cd pixi

# 1. Create the Freefall runtime virtualenv
py -3.12 -m venv freefall_runtime\.venv

# 2. Install upstream Freefall (credit: https://github.com/walidboulanouar/freefall)
freefall_runtime\.venv\Scripts\python.exe -m pip install --upgrade pip
freefall_runtime\.venv\Scripts\python.exe -m pip install "git+https://github.com/walidboulanouar/freefall.git"

# 3. Verify
freefall_runtime\.venv\Scripts\freefall.exe --version
```

PIXI talks to Freefall through its own loopback OpenAI-compatible planner bridge, so
Freefall's model is set to PIXI's `pixi-planner` bridge model rather than a direct
provider key. Make sure a vision-capable model is connected in OpenCode/PIXI. When
configured, `GET http://127.0.0.1:8765/api/control/state` reports Freefall as
available.

---

## Configuration

PIXI reads environment variables from `pixi/.env`. Copy the example file first:

```powershell
cd pixi
copy .env.example .env
```

### Server & WhatsApp

```env
PIXI_HOST=127.0.0.1
PIXI_PORT=8765

# WhatsApp contact number for PIXI updates (with country code)
WHATSAPP_NUMBER=+923490704392

# WhatsApp group PIXI listens to (exact name, case-insensitive)
WHATSAPP_GROUP=PIXI

# WebSocket bridge port used between the Python server and Node bridge
WHATSAPP_WS_PORT=8766
```

### AR mode (optional)

```env
# Optional MapTiler geocoding key (Photon/Nominatim/Overpass work without it)
MAPTILER_KEY=

# Local phone hardware relay (defaults shown; LAN-only, no cloud relay)
PIXI_AR_MOBILE_HOST=0.0.0.0
PIXI_AR_MOBILE_PORT=8767
```

If Windows Firewall prompts, allow the relay port on private networks so your phone
can reach the QR link. The phone page and relay stay on your local network.

### Voice input, VAD & transcription (optional)

```env
# Audio validation / duration limits (seconds)
PIXI_AUDIO_MIN_DURATION=0.35
PIXI_AUDIO_MAX_DURATION=120

# VAD: auto uses Silero when a local model is configured, else energy VAD
PIXI_VAD_ENABLED=1
PIXI_VAD_BACKEND=auto
# Optional local Silero TorchScript model; never downloaded at startup
PIXI_SILERO_VAD_MODEL=
PIXI_VAD_THRESHOLD=0.5
PIXI_VAD_ENERGY_FLOOR=0.006
PIXI_VAD_SILENCE_PEAK=0.004
PIXI_VAD_MIN_SPEECH_MS=120
PIXI_VAD_TRIM_PADDING_MS=150

# Existing STT provider metadata labels + confidence threshold
PIXI_STT_PROVIDER=google_web_speech
PIXI_STT_MODEL=google-web-speech
PIXI_STT_CONFIDENCE_THRESHOLD=0.6

# Optional user terms, comma-separated. Use "Term=alias1|alias2" for aliases.
PIXI_STT_VOCABULARY=
```

User-defined vocabulary can also be stored in the `stt_vocabulary` app setting.
Persona names are added to the contextual vocabulary automatically. The active
STT integration remains the existing free Google Web Speech path; no paid
speech provider is required.

### Long-term memory & embeddings (optional)

```env
# auto = Sentence Transformers if installed, else built-in hashing fallback
# local = always built-in hashing; required/on = require Sentence Transformers
# off = FTS5-only (no embeddings)
PIXI_EMBEDDINGS=auto
PIXI_EMBEDDING_MODEL=sentence-transformers/all-MiniLM-L6-v2
PIXI_EMBEDDING_DEVICE=cpu
# Vector size for the built-in hashing fallback (32-2048)
PIXI_EMBEDDING_HASH_DIM=256
PIXI_EMBEDDING_LOCAL_ONLY=0
```

All modes are local; no cloud embedding API is used. Memory database migrations run
automatically on startup with a WAL-safe backup written to `pixi/data/backups/`
before structural changes.

### OpenCode model chain

```env
# Preferred model (tried first)
OPENCODE_MODEL=groq/openai/gpt-oss-20b

# Comma-separated fallback chain, tried in order on real failures
OPENCODE_MODELS=groq/openai/gpt-oss-20b,groq/openai/gpt-oss-120b,groq/qwen/qwen3.8-27b,opencode/deepseek-v4.1-flash-free,opencode/iceman-free,opencode/nemotron-3.5-super-vl-free,opencode/flint-v1.1-free,opencode/muse-ember-1.1-free,opencode/mimo-v2.6-flash-free,opencode/hy4-flash-free,opencode/subq-savant-1.4-free,opencode/nemotron-3.5-lightning-free,opencode/tidepool-alpha-free

# Cooldown (seconds) before retrying a failed/rate-limited model
OPENCODE_MODEL_COOLDOWN=1800
```

> PIXI does not ping or pre-warm models in the background. The active model rolls to
> the next model in the chain only when a real request fails. If every free model is
> rate-limited, wait for the quota reset or connect another provider in OpenCode.

### Whole-PC control (Freefall)

```env
# Planner model exposed through PIXI's loopback /v1/chat/completions bridge
FREEFALL_MODEL=pixi-planner

# Maximum Freefall agent turns before the task fails
FREEFALL_MAX_TURNS=12

# Per-task timeout in seconds
FREEFALL_TIMEOUT=240
```

Freefall runs from `pixi/freefall_runtime/.venv` with `--decider local`,
`FREEFALL_COORDINATE_SPACE=pixels`, `FREEFALL_MAX_EDGE=1280` (the vision model
receives 1280 px screenshots and Freefall maps them back to physical pixels) and
`FREEFALL_FPS=3`. Images and run logs are kept under `pixi/data/freefall` and
`pixi/data/freefall_runs`.

The legacy Agent S3 fallback still reads its own `AGENT_S_*` settings from
`pixi/.env.example`; it is only used when Freefall is unavailable.

---

## First run

When PIXI opens:

1. Complete the first-time setup (character, optional voice/face enrollment, profile).
2. Start chatting, or launch an app from the ribbon.
3. Open **Settings** to edit your user profile (name, preferred address, pronouns,
   location) and manage characters.
4. Click **Connect Mobile Device** to link WhatsApp and show the QR code; after
   linking, messages you send in the WhatsApp group named `PIXI` are handled by PIXI
   and answered in the same group.
5. Use the **Character Workspace** to watch characters and tasks work.
6. Ask for a desktop task (for example "open Calculator and add 12 + 30"). PIXI opens
   the app from the ribbon, embeds it in the app box when possible, runs Freefall inside
   that app window, and shows the result in the task panel. Ask the manager a follow-up
   like "what did you just calculate?" — it remembers the teammate's output.
7. Click the **AR** segment in the workspace toolbar to open the AR / VR HUD. Search
   nearby places, start navigation, talk to PIXI, or connect a phone from the menu.

Notes:
- Voice/face features are optional and depend on your local hardware.
- UWP/MSIX apps cannot be reparented into another window on Windows, so PIXI opens
  them as a normal standalone window instead. Freefall's mouse bounds still follow that
  window and stay above the taskbar.
- Desktop automation requires the optional Freefall runtime (see
  [Install & run on Windows](#install--run-on-windows)); without it PIXI falls back to
  legacy Agent S3 if available.

---

## Useful commands

### Start manually (backend only)

```powershell
cd pixi
.\.venv\Scripts\Activate.ps1
python -m uvicorn app.main:app --host 127.0.0.1 --port 8765
```

### Start the desktop shell

```powershell
cd pixi
npm start
```

### Update dependencies

```powershell
cd pixi
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
npm install
```

### Restart the WhatsApp bridge only (keeps the linked session)

Kill only the `node.exe` process whose command line includes `whatsapp_bridge.js`.
PIXI's supervisor restarts it automatically and reuses the saved login.

### Check health

```powershell
Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8765/api/health
Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8765/api/whatsapp/status
Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8765/api/control/state
```

---

## Troubleshooting

### "Python was not found"
Install Python 3.11/3.12 from <https://www.python.org/downloads/> and select
**Add Python to PATH**. Reopen PowerShell.

### `pip install` fails
Make sure you are on Python 3.11/3.12 (not 3.14), upgrade pip, then retry:

```powershell
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### "opencode is not installed or not on PATH"
Install OpenCode CLI from <https://opencode.ai>, restart PowerShell, and verify with
`opencode --version`.

### Replies fail with model/quota errors
PIXI automatically tries the next model in `OPENCODE_MODELS`. If all free models are
rate-limited, wait for the reset or connect a provider/subscription in OpenCode.

### Port 8765 is already in use
Close the existing PIXI instance, or use another port:

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8766
```

### WhatsApp QR does not appear / bridge not ready
- Check `http://127.0.0.1:8765/api/whatsapp/status`:
  `bridge_running`, `bridge_connected`, and `bridge_ready` should all be `true`.
- Check `pixi/data/whatsapp_bridge.log` for bridge messages.
- Make sure Google Chrome is installed and `npm install` ran in `pixi/`.

### WhatsApp is linked but PIXI ignores my group messages
- The group name must be exactly the value of `WHATSAPP_GROUP` (default `PIXI`,
  case-insensitive, surrounding spaces ignored).
- The bridge log prints `[bridge] Ignoring group "<name>" (listening for "PIXI")` once
  for every other group; if you see your group there, rename it or update
  `WHATSAPP_GROUP` in `pixi/.env` and restart PIXI.
- When it receives a message, the bridge logs
  `[bridge] WhatsApp message from ... in "PIXI": ...`.
- Restart the PIXI server after changing `pixi/.env`.

### Desktop automation says Freefall is unavailable
- Install the optional runtime into `pixi/freefall_runtime/.venv` as shown in
  [Install & run on Windows](#install--run-on-windows), and make sure
  `pixi/freefall_runtime/.venv/Scripts/python.exe` exists.
- Check `http://127.0.0.1:8765/api/control/state` for Freefall availability and confirm
  a vision-capable planner model is connected through OpenCode/PIXI's loopback bridge.
- If Freefall is not installed, PIXI tries legacy Agent S3 and otherwise reports that
  desktop automation is unavailable.

### Automation opens an app as a standalone window instead of the app box
UWP/MSIX apps and some apps that refuse reparenting cannot be embedded on Windows, so
PIXI opens them as normal windows. Freefall still clamps mouse input to that window's
bounds intersected with the desktop work area.

### Weather shows `--°`
The topbar weather needs internet access to fetch a coarse location and the forecast.
Check `pixi/data/logs/electron_server.log` for `geolocation lookup failed` lines.

---

## Project layout

```text
PIXI/
├─ README.md                       ← this guide
├─ LICENSE
└─ pixi/
   ├─ app/                         ← FastAPI backend
   │  ├─ main.py                   ← HTTP + WebSocket API, WhatsApp pipeline, startup
   │  ├─ agent.py                  ← brain: decider orchestration, sessions, manager/director, workers, models
   │  ├─ orchestrator.py           ← central request coordination: categories, plans, persisted lifecycle, approvals, specialists, verification
   │  ├─ monitor.py                ← proactive background monitoring: deterministic checks, dedupe, quiet hours, autonomy, startup briefing
   │  ├─ tools.py                  ← PC tool dispatch, approvals, verification integration + audit, cleanup loop
   │  ├─ verification.py           ← independent outcome verification, redaction/fingerprints, PIN/phrase confirmation, voice replay guard
   │  ├─ db.py                     ← SQLite storage (personas, turns, memories, tasks, audit), versioned migrations + backups
   │  ├─ memory.py                 ← transcript sessions, categories/provenance, hybrid recall, contradictions, intentions, compact context
   │  ├─ embeddings.py             ← optional local Sentence Transformers + built-in offline hashing embedding fallback
   │  ├─ characters.py             ← character generation (art, poses, persona)
   │  ├─ whatsapp.py               ← WhatsApp actions, directory merge, schedules
   │  ├─ whatsapp_ws_server.py     ← WebSocket relay between UI, bridge and agent
   │  ├─ whatsapp_bridge.js        ← Node bridge (whatsapp-web.js + WebSocket)
   │  ├─ whatsapp_bridge.py        ← Python supervisor for the Node bridge
   │  ├─ whatsapp_worker.py        ← legacy screen-based worker (not the WS channel)
   │  ├─ spotify.py                ← Spotify Web API control
   │  ├─ agent_s.py / overlay.py   ← legacy Agent S3 fallback + screen overlay
   │  ├─ freefall.py               ← Freefall supervisor, ribbon app catalogue, app-box open handshake, window bounds
   │  ├─ freefall_runner.py        ← Freefall runner inside freefall_runtime/.venv with app-window mouse clamping
   │  ├─ ar.py                     ← AR backend: /api/ar places, directions, command brain, voice, mobile pairing relay (port 8767)
   │  ├─ audio.py                  ← audio validation, 16 kHz mono PCM conversion, VAD, silence trimming
   │  ├─ stt.py                    ← speech-to-text (Google Web Speech) + transcription metadata/vocabulary
   │  ├─ voice.py / face.py / mood.py
   │  ├─ media.py / google.py / grok.py
   │  └─ config.py                 ← paths, env settings, VERSION
   ├─ electron/                    ← desktop shell
   │  ├─ main.js                   ← window lifecycle, IPC, app list, embed helper, weather location
   │  ├─ preload.js                ← safe renderer bridge (window.pixiDesktop)
   │  ├─ embed_app.ps1             ← native SetParent embedding, clipping, window bounds/work area, legacy DWM thumbnail helper
   │  └─ list_apps.ps1             ← Start-menu app enumeration + ribbon filters
   ├─ static/                      ← UI (no build step)
   │  ├─ index.html                ← PIXI shell + AR HUD markup, mobile pairing modal, cache-busted assets
   │  ├─ style.css                 ← layout, morph animation, app overlay
   │  ├─ app.js                    ← UI, world app embedding, weather, ribbon, tasks, AR mode hooks
   │  ├─ ar.css                    ← AR HUD styling: frame, menu, panels, chat, compass, cue, camera dock, map/app box
   │  ├─ ar.js                     ← AR view: camera, compass, map, search, routing, nav cue, command brain, voice, phone link
   │  ├─ hud.png                   ← AR HUD visor/chin frame overlay
   │  └─ pixi_profile.png          ← PIXI logo
   ├─ freefall_runtime/            ← upstream Freefall virtualenv (git-ignored)
   ├─ scripts/                     ← helper scripts
   ├─ data/                        ← local runtime data (git-ignored)
   │  ├─ app_catalog.json          ← application ribbon catalogue for automation app selection
   │  ├─ freefall/                 ← Freefall app data + screenshots
   │  ├─ freefall_runs/            ← Freefall run logs and artifacts
   │  └─ session_context/<key>/    ← generated rules.md + context.md per brain session
   ├─ tests/                       ← unit tests (action safety, proactive monitor, memory upgrade, memory API, orchestrator, voice upgrade)
   ├─ requirements.txt
   ├─ package.json                 ← Electron + WhatsApp bridge dependencies
   ├─ run.cmd / run.ps1            ← Windows launcher
   └─ .env.example
```

---

## Version

**PIXI Version: 5.2.5**

- Local-first desktop AI companion for Windows
- Action verification, permissions and security: structured independent verification
  of every tool result (success only when verified; uncertain/failed/not-executed/
  awaiting-approval states never report success), explicit risk categories on top of
  allow/ask/deny, fingerprint-bound single-use expiring approvals with PIN or typed
  phrase confirmation for high-risk actions, redacted schema v4 audit logging for
  tools and approvals, voice replay rejection with strong confirmation for sensitive
  operations, and verified Freefall/Agent S3 task reporting
- Proactive intelligence: deterministic background monitoring for upcoming Google
  Calendar events, overdue intentions, failed background tasks, low battery/disk,
  local Git projects (uncommitted/unpushed/behind/conflicts with optional throttled
  non-interactive fetch) and GitHub issues/PR reviews/failed Actions workflows;
  persistent deduplicated SQLite notifications (schema v3), priorities, quiet hours,
  acknowledge/dismiss, startup briefing integration, alerts panel + settings UI,
  autonomy levels 1-3 with explicit allow-listed scopes dispatched through PIXI's
  tool safety/approval system, and clean service shutdown
- Character voice shaping: universal local DSP pitch/tone (natural/warm/soft/bright/crisp
  and combined presets) for Edge/Fish/SAPI, distinct built-in character defaults,
  persona/onboarding/character tone and pitch controls with previews, materialized
  defaults for custom characters, and versioned one-time TTS cache migration
- Long-term memory upgrade: five categories, provenance/quality controls, hybrid FTS5 +
  local embeddings (optional Sentence Transformers with built-in offline hashing
  fallback), contradiction/value-change detection with preserved history, prospective
  intentions, compact context, versioned migrations with backups, complete memory API
  and memory panel controls
- Central orchestration layer: heuristic-first routing with LLM fallback, structured
  categories, explicit plans, persisted local task lifecycle (SQLite) and approvals,
  reasoning-tier selection, specialist dispatch over existing integrations, verified
  results and cancellation
- Full AR / VR HUD mode with navigation, map search, compass, voice, phone sensors
  and embedded app box
- Voice input upgrade: audio validation, 16 kHz normalization, optional Silero VAD
  with energy fallback, silence trimming, multilingual transcription metadata and
  confidence-aware confirmation for uncertain dangerous commands
- License: MIT (see `LICENSE`)
