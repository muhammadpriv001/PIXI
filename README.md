<p align="center">
  <img src="pixi/static/pixi_profile.png" alt="PIXI" width="140" />
</p>

<h1 align="center">PIXI — Personal Interactive eXpression Interpreter</h1>

<p align="center">
  A local-first AI desktop companion for Windows with multi-character brains,<br/>
  a real desktop app ribbon, whole-PC control, voice, WhatsApp, and an<br/>
  isolated red-team / security-maker operator (Decepticon).
</p>

<p align="center">
  <img alt="Version" src="https://img.shields.io/badge/version-9.1.0-6366f1" />
  <img alt="Platform" src="https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0ea5e9" />
  <img alt="Backend" src="https://img.shields.io/badge/backend-FastAPI-009688" />
  <img alt="Desktop" src="https://img.shields.io/badge/desktop-Electron-47848f" />
  <img alt="Brain" src="https://img.shields.io/badge/brain-OpenCode%20CLI-111827" />
  <img alt="License" src="https://img.shields.io/badge/license-MIT-green" />
</p>

<details><summary>🤖 Jarvis-inspired upgrades (independent reimplementation)</summary>

Since PIXI Version 5.1.0, PIXI incorporates several design ideas from [Jarvis](https://github.com/EricTechPro/jarvis) by EricTechPro (AGPL-3.0-only), reimplemented clean-room for the MIT-licensed PIXI project. No Jarvis source code was copied.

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
2. [The PIXI brain – how it thinks](#the-pixi-brain--how-it-thinks)
3. [Sessions – one independent brain per role and character](#sessions--one-independent-brain-per-role-and-character)
4. [How a message flows end-to-end](#how-a-message-flows-end-to-end)
5. [Features](#features)
6. [AR / VR HUD mode](#ar--vr-hud-mode)
7. [Desktop automation with NVIDIA NOCA (Monitor 2)](#desktop-automation-with-nvidia-noca-monitor-2)
8. [NVIDIA PersonaPlex — Personas, Voices & Google Colab GPU Setup](#nvidia-personaplex--personas-voices--google-colab-gpu-setup)
9. [Decepticon: red-team and security maker](#decepticon-red-team-and-security-maker)
10. [Install & run on Windows](#install--run-on-windows)
11. [Configuration](#configuration)
12. [First run](#first-run)
13. [Useful commands](#useful-commands)
14. [Troubleshooting](#troubleshooting)
15. [Project layout](#project-layout)
16. [Version & changelog](#version)

> **Release history:** full version notes from Version 1.0.0 to the current release are maintained in [CHANGELOG.md](CHANGELOG.md). This README documents the current product only.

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
- **Real desktop presence & isolated Monitor 2 automation.** The Electron shell stays
  pinned to Monitor 1 (untouched), mirrors a local virtual second monitor edge-to-edge
  inside PIXI's unified application view box via hardware-accelerated `desktopCapturer`,
  and drives Windows apps full-window maximized on Monitor 2 with
  [NVIDIA NOCA](https://github.com/NVIDIA/NOCA). Freefall and Agent S3 remain as optional
  legacy fallbacks (`PIXI_LEGACY_AUTOMATION_FALLBACK=0` by default).
- **Free live web search & multi-provider model chaining.** Built-in DuckDuckGo / Wikipedia
  live search grounds any LLM in real web results with zero search API keys, and both OpenCode
  and NOCA support automatic fallback chaining across Gemini, Kilo, OpenRouter, Groq, OpenCode,
  and NVIDIA NIM.
- **NVIDIA PersonaPlex conversational personas & voices.** Powered by
  [NVIDIA PersonaPlex](https://github.com/NVIDIA/personaplex) (`pixi/app/personaplex.py`)
  with 18 built-in voices, customizable tone and speaking-style profiles per character,
  strict local per-user storage (`pixi/data/personaplex_profiles/`), fast CPU mode, and
  optional remote GPU audio via the included Google Colab L4 notebook
  (`pixi/scripts/personaplex_colab.ipynb`).
- **Fast sub-2s chat, multi-character handoffs & living workspace.** Direct HTTP intent
  routing keeps Main and AR responses fast without hardcoded keywords, supports sequential
  multi-character `team_round` handoffs with per-character voice playback, injects live
  Google Calendar & Gmail context into every character, and brings idle Character
  Workspace crew members to life with LLM-driven movement and thought bubbles.
- **Decepticon red-team & security maker.** A built-in red-hooded operator character
  that runs target-blind red-team engagements in an isolated Docker sandbox or builds
  security tooling in internet-enabled maker mode, with a hard scope-fingerprint gate.
- **Multiple input channels.** The PIXI UI, voice, and the WhatsApp group named
  `PIXI` (with live QR pairing and built-in scheduled messages) all feed the same brain.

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
| **Decepticon (red-team & security maker)** | Built-in character (`pixi/scripts/create_decepticon.py`, sprites in `pixi/avatars/decepticon/`) with a conversational front in PIXI and an isolated Docker execution stack: target-blind red-team engagements, internet-enabled maker mode, scope-fingerprint approval gate, grounded findings/report explanations, and live runtime status from `run.ps1` or the API. |
| **Decider routing & orchestration** | Six public routes (`whatsapp`, `spotify`, `pc_control`, `task`, `chat`, `visual`) with heuristic-first classification, LLM decider fallback, structured categories, explicit plans, reasoning-tier selection, approval/clarification handling, persisted local task lifecycle tracking (SQLite `orchestrator_tasks`), result verification and cancellation. |
| **Long-term memory** | Five categories, provenance/quality controls, hybrid FTS5 + local embedding retrieval (optional Sentence Transformers, built-in offline hashing fallback), duplicate/contradiction handling with preserved history, prospective intentions, compact prompt context and a memory panel with filters/archive/importance/reindex controls. Also includes automatic learning from conversations, history backfill, memory-worthy Google Calendar event import, companion growth/maturity stages (schema v5 `companion_growth`), LLM-assisted reflection with a reliable **Reflect now** action, live WebSocket updates, and a themed growth-panel Memory modal. |
| **Proactive monitoring** | Deterministic background checks for calendar events, overdue intentions, failed background tasks, low battery/disk, local Git projects (dirty/unpushed/behind/conflicts with optional bounded fetch) and GitHub issues/PR reviews/failed workflows; persistent deduplicated notifications with quiet hours, priorities, acknowledge/dismiss, startup briefing integration, autonomy levels 1-3 and explicitly allow-listed tool-safe automation. |
| **Manager & workers** | Manager character delegates action tasks to the most suitable free teammate; per-character task queues with live progress in the UI. Worker outputs are shown to the user and recorded in the manager's shared `team` context so follow-ups keep the teammate's result. |
| **App ribbon & embedding** | Launch desktop apps directly inside the "Your World" app box (New mode), the rendered office floor (Character Workspace), or the AR map card; smooth morph to half-screen width, native window clipping, maximize/close controls, UWP fallback, and a curated app list. Automation opens apps from their ribbon entry, embeds them in the active mode's app area when possible, and clamps Freefall input to the rendered app-area bounds in all three modes. |
| **Whole-PC control** | [Freefall](https://github.com/walidboulanouar/freefall) (MIT, by the Freefall authors and contributors) drives mouse and keyboard inside the opened app window only, with a breathing screen border + Drop cursor overlay. Agent S3 is a legacy fallback when Freefall is unavailable. |
| **Action safety, verification & audit** | Allow/ask/deny policy with explicit risk categories (`read_only`, `reversible`, `destructive`, `security_sensitive`, `financial_external`, `system_modification`), independent post-action verification (success is never reported without verified evidence), fingerprint-bound single-use expiring approvals with PIN/typed-phrase confirmation for high-risk actions, redacted SQLite audit trail (schema v4), and voice replay rejection. |
| **AR / VR HUD** | Full-window AR cockpit with HUD frame, section menu, clock/weather, route metrics, chat panel with clickable location pills, always-on circular map at bottom-left, navigation-only destination type-ahead, center navigation cue, compass, chin visual-source dropup, PC app dock, voice command, and phone sensor/camera pairing. The main backdrop defaults to completely transparent; the bottom-right smart box defaults to a live camera view with its own camera-device dropdown and can host a clipped app, an in-box Three.js visual, or the saved Media Library viewer. |
| **Visual Intelligence & Media Library** | One shared real-time camera service across New Mode, Character Workspace and AR (continuous sampled frames → throttled on-device object/face/motion analysis → structured visual context for the LLM, never keyword commands). Manual **Capture** and **Record** buttons save photos/recordings into the shared, date-foldered, git-ignored Media Library (`pixi/media/YYYY/MM/DD/images|videos`, SQLite metadata) and embed them in chat without ever auto-sending them to the Manager. Includes the shared recording state machine and morphing timer badge, a filterable media manager (date/type/text/subject), camera-device selection shared by all views, natural-language visual teaching/memory with authorization gates, and a separate opt-in, consent-gated internet identity investigation for locally unknown faces that never presents candidates as confirmed. The camera is **activated autonomously on demand**: when a request needs live sight the assistant itself requests the shared camera, waits for a fresh sampled frame, answers with that live context and releases the camera after an idle window (capture/recording also open the camera without a manual preview). |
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
| **Top-left menu** | Scrollable AR carousel (Camera, Capture, Recorder, Media, Navigation, Apps, Phone) with arrows/drag/wheel; shows a 5-item window and loops. Back/Exit is a separate pinned control on the right of the carousel bar (not a scrollable option). |
| **Top-center** | Local time and weather from PIXI's clock/weather data. |
| **Top-right** | Current-section badge (icon + label) and far-right route metrics: distance, ETA, duration, status. |
| **Left chat panel** | Same PIXI/OpenCode brain; full untruncated multi-paragraph replies, history, location pills that focus map pins, text input and hold-to-talk mic. |
| **Bottom-left circular map** | Always-on Leaflet map clipped into a circle (old compass pocket) at a slightly zoomed-out default level. Navigation dots, place and route markers, search results and live map updates render inside it and stay visible in every section and box mode. |
| **Bottom-right compass** | Rotating compass dial, needle, heading degrees and cardinal direction driven by device orientation, phone compass or manual aim. |
| **Bottom-center chin** | Upward-opening visual-source dropup: completely transparent (smart glasses), webcams, Phone sensors (GPS + compass) and Phone camera + sensors. Phone sensors drive GPS and heading automatically whenever a phone is connected, even if another visual source is selected. |
| **Bottom-right smart box** | Defaults to a live camera view with a camera-device dropdown in its header (cameras only, no transparent option). Switches to the **app** dock / clipped embedded application, an **in-box visual** (interactive Three.js visual with title bar and back-to-map button), or **media selection** (photos/recordings viewer with prev/next arrows shown only when several items match). In Navigation without an active route the same region shows the destination type-ahead panel. |
| **Carousel Capture / Recorder / Media** | The section carousel also exposes Capture and Recorder buttons plus Media selection. Capture shows a neon-green preview centered above the chin for ~1s; Recorder shows the first frame with a play symbol for ~1s and then a compact timer + stop pill; Media opens the right-side Smart Box viewer. Command status lines use the real Manager persona name ("`<Manager>` is processing your command."), never provider or model names. |
| **Center** | Compact navigation cue with three chevrons rotating toward the active route target, plus distance and next maneuver. |

### Smart-box live vision (pose + hands + objects)

The smart-box camera view ships with a real-time on-device tracking and
server-throttled object-detection overlay, active by default when a camera is open:

- **Pose** (on-device): MediaPipe Pose Landmarker `lite` (`numPoses=1`) with GPU
  delegate and CPU fallback; `full` is available from the AR Settings panel.
  Pose landmarks are visibility-gated (`>= 0.5`) and EMA-smoothed (`alpha=0.28`).
- **Hands** (on-device): MediaPipe Hand Landmarker adds 21 finger joints per hand
  (up to 2 hands), so full hand/finger tracking is drawn alongside the body
  skeleton. Pose finger-detail points are suppressed to avoid duplicate "small hand"
  artifacts.
- **AR overlay**: skeleton lines/joints + joint angle labels (elbows, knees,
  shoulders, hips, torso lean) and labeled object boxes. The camera feed uses
  `contain` fit (whole frame visible, no crop) and the overlay is aligned to it.
- **Objects** (server-side, throttled): `POST /api/ar/detect` is gated by
  `PIXI_LIVE_OBJECT_FPS_CAP` (default 5 Hz), downscaled to `PIXI_LIVE_FRAME_WIDTH`
  (default 640 px JPEG), and skipped while a request is in flight. Last boxes
  stay on screen between ticks. Modes: `open_vocabulary` (default), `known`
  (RT-DETR), `specific` (taught embeddings), `combined`.
- **Taught objects priority**: when taught-object embeddings exist, detections are
  refined in all modes so a matching taught object overrides a generic label
  (e.g. your mug vs mug / your phone vs cell phone); unmatched detections keep
  their general label. Similarity threshold: `PIXI_OBJECT_SPECIFIC_SIMILARITY`
  (default `0.60`).
- **Teach in main Settings**: Settings > AR object teaching supports upload photos,
  local folder path, or live camera capture (with camera-device dropdown), taught
  object dropdown/list, and delete. Taught embeddings are stored locally in SQLite
  (`PIXI_OBJECT_DB_PATH`).
- **Camera device selection**: Settings includes camera dropdowns for face
  enrollment and AR object-teaching capture.
- **Assets/runtime**: MediaPipe assets are vendored under
  `pixi/static/vendor/mediapipe/` and `pixi/static/models/`. Object detections
  require `ultralytics` (`rtdetr-l.pt` / `yolov8s-worldv2.pt` download lazily on
  first use). Run tests with
  `.venv\Scripts\python.exe -m unittest tests.test_ar_vision -v` from `pixi/`.

### AR brain actions

`POST /api/ar/command` accepts live AR context (location, clock, nearby places,
active route, active box mode `box_mode`, `active_visual`, existing `visuals`, recent
history) and returns one resolved action plus a `mode` flag (`map`, `app`,
`visual`, or `current`) and `restore`. The brain decides this from intent and
state - there are no hotwords or keyword matching.

- **Smart-box rule**: by default, commands update status/route/search state
  without auto-switching the smart box away from the current view (camera stays
  camera). The panel changes only when the user explicitly asks to show/switch a
  panel/mode, selects it from the carousel, or the work genuinely requires a
  visible panel. Temporary work panels can return via `restore`.
- **`navigate`** - start routing to a place/category/ordinal/pronoun reference
  (updates route/state; shows map panel only when explicitly requested).
- **`eta`** - distance/time for a named or previously listed place.
- **`search`** - find nearby places without starting a route.
- **`cancel`** - stop the active route.
- **`recenter`** - recenter map state on the user.
- **`visual`** - create/edit/load a Three.js visual in the AR box (`new`/`edit`/`load`).
- **`mode`** - explicit panel switch between `map` / `app` / `visual`.
- **`pc`** - pass the request to the same PIXI desktop-control/chat pipeline.
- **`chat`** - normal conversation.

When a route is active, the main-screen navigation cue remains visible even if
the smart box stays in camera mode.

### Phone hardware link

Choosing **Connect Mobile Device** creates a pairing session and shows a QR code and
LAN URL (`http://<lan-ip>:8767/m?code=...`). The phone page streams GPS, compass
heading and camera frames to the desktop over the local WebSocket relay. When a phone
is connected, its GPS and compass heading are always used for location and compass,
regardless of which visual source is selected in the chin dropup; the phone camera is
only shown when **Phone camera + sensors** is chosen. If phone browsers block sensors
on plain HTTP, the page offers approximate IP location and a manual aim dial. Nothing
is sent outside your local network.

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

## Desktop automation with NVIDIA NOCA (Monitor 2)

PIXI's PC-control tasks are powered by **[NVIDIA NOCA](https://github.com/NVIDIA/NOCA)**
running on an isolated **virtual second monitor** (Monitor 2), while PIXI's Electron
window stays pinned and untouched on Monitor 1.

How PIXI uses NOCA:

1. **Zero-touch setup via `run.ps1`.** On first run, `pixi/run.ps1` automatically
   installs the signed Virtual Display Driver (`pixi/scripts/install_virtual_display.ps1`),
   extends Windows onto Monitor 2, and installs the NOCA agent + Windows controllers
   (`pixi/scripts/setup_noca.ps1`) inside the git-ignored `pixi/noca_runtime/` folder.
2. **Separate maximized windows on Monitor 2.** Launching an app from the ribbon or via
   NOCA opens it full-window maximized on Monitor 2 (passing `--new-window` for browsers
   and VS Code so existing Monitor 1 windows are never stolen). PIXI's unified application
   view box displays a smooth, view-only, edge-to-edge live mirror of Monitor 2 using
   Electron's hardware-accelerated `desktopCapturer` (`<video>`), with no automation
   cursor or border overlays.
3. **Free multi-provider model chaining (`/api/noca/v1`).** `pixi/app/noca_provider.py`
   exposes a loopback OpenAI-compatible proxy that walks `NOCA_MODEL` → `NOCA_MODELS`
   across Google AI Studio (`GEMINI_API_KEY`), Kilo Code (`KILO_API_KEY`), OpenRouter
   (`OPENROUTER_API_KEY`), OpenCode (`OPENCODE_API_KEY`), Groq (`GROQ_API_KEY`), NVIDIA
   NIM (`NVIDIA_API_KEY`), or custom endpoints, with automatic cooldowns, vision/text
   routing, JPEG screenshot compression, and Gemini schema/thought-signature adaptation.
4. **PIXI UI & 3-mode control.** Requests to switch PIXI's 3 built-in UI modes (**Main**,
   **Character Workspace**, **AR mode**), open/close PIXI's embedded application view,
   minimize/maximize PIXI, or close opened Monitor 2 apps are handled directly via
   `desktop_view` and `close_app` (both in main chat and in AR mode).
5. **Legacy fallbacks.** [Freefall](https://github.com/walidboulanouar/freefall) (MIT)
   and Agent S3 remain in the codebase as disabled fallbacks by default
   (`PIXI_LEGACY_AUTOMATION_FALLBACK=0`).

---

## NVIDIA PersonaPlex — Personas, Voices & Google Colab GPU Setup

PIXI v9.1.0 combines **System 1** ([NVIDIA PersonaPlex-7B](https://github.com/NVIDIA/personaplex)
full-duplex speech-to-speech on `:8998`) and **System 2** (self-hosted vision-capable **vLLM**
OpenAI API on `:8000` — `Qwen/Qwen2.5-VL-7B-Instruct` on A100 40/80GB or L4 native FP8
`Qwen/Qwen2.5-VL-3B-Instruct` on L4 24GB) behind **one unified `aiohttp` gateway on port `8765`**
(never `8080`, which Colab occupies) and a single reverse tunnel (`cloudflared` with `localhost.run`
SSH fallback).

- **$0 per-API-call LLM/VLM as primary:** When your Colab gateway is live, `pixi/app/colab_gateway.py`
  automatically places it FIRST across direct chat/JSON (`grok.py`), NOCA vision/text (`/api/noca/v1`),
  OpenCode CLI (`opencode.json` auto-synced), and all model profiles — while keeping your existing
  Groq/Gemini/Kilo/OpenRouter/OpenCode chain as an automatic fallback whenever Colab is offline.
- **Self-restarting on startup (`run.ps1` / `run.cmd`):** Save your Colab notebook URL & tunnel URL
  in **Settings → Colab GPU Server** (persisted in git-ignored `pixi/data/colab_state.json`). On
  every launch, `pixi/scripts/colab_auto_restart.py` probes `GET <health_url>` (3 s timeout); if
  Colab idled out, it opens the notebook and sends `Ctrl+F9` (Run All) automatically
  (`PIXI_SKIP_COLAB_WAKE=1` disables it).
- **Full-duplex binary WebSocket (`/ws/app` & `pixi/static/personaplex-duplex.js`):** Single binary
  protocol (`0x00` handshake, `0x01` 24 kHz Ogg/Opus audio, `0x02` live UTF-8 text tokens, `0x03`
  JSON control/intent with `epoch_id` cancellation), hardened for Windows `websockets` v14+
  (`ssl.create_default_context()`, `family=socket.AF_INET`, `ping_interval=None`, `< 44 KB` chunking).
- **Multimodal chat attachments (images & documents):** Click the paperclip button in the chat
  composer, drag-and-drop files, or paste screenshots (`Ctrl+V`) to attach up to 4 images
  (`.png`, `.jpg`, `.jpeg`, `.webp`, `.gif`, `.bmp`, `.tif`, `.avif`, `.heic`) or documents
  (`.pdf`, `.docx`, `.doc`, `.xlsx`, `.pptx`, `.rtf`, `.txt`, `.md`, `.csv`, `.json`, code).
  Attachments route directly to your $0 Colab `Qwen2.5-VL` VLM primary (with automatic cloud
  vision fallback).

### Operating modes

| Mode | Hardware needed | What it does |
|---|---|---|
| **Lightweight CPU mode** (`PERSONAPLEX_MODE=auto`, default when no server URL is set) | Any CPU-only Windows PC (0 GB VRAM, no 15 GB download) | Runs fast persona/tone-conditioned replies through PIXI's active LLM chain + voice playback, keeping all per-user character profiles strictly local. |
| **Full-duplex GPU mode** (`PERSONAPLEX_URL` set or local `:8998` server running) | **Google Colab Pro L4 GPU** (recommended) or local NVIDIA GPU (16–24 GB+ VRAM) | Streams real-time speech-to-speech through NVIDIA PersonaPlex-7B (`moshi.server`) using any of the 18 built-in PersonaPlex voices (`NATF0–3`, `NATM0–3`, `VARF0–4`, `VARM0–4`). |

All per-user persona customizations (voice, tone, speaking style, custom prompt overrides) are
stored **strictly locally** in `pixi/data/personaplex_profiles/<user_scope>/` (git-ignored) and
are never committed or shared across users.

---

### Step 1 — Accept the Hugging Face license & create a Read token (`HF_TOKEN`)

`nvidia/personaplex-7b-v1` is a gated Hugging Face repository. Before running the 7B weights
(on Colab or locally):

1. Sign in to Hugging Face and open:
   **<https://huggingface.co/nvidia/personaplex-7b-v1>**
2. Review the NVIDIA Open Model License and click **Agree and access repository**.
3. Open **<https://huggingface.co/settings/tokens>** → **Create new token**.
4. Choose **Token type: Read** (no write permissions needed), name it e.g. `pixi-personaplex`,
   and copy the generated `hf_...` token.
5. Keep this token private — store it in **Google Colab Secrets** (for Colab) and/or `pixi/.env`
   (which is git-ignored). Never commit `HF_TOKEN` to the repository.

---

### Step 2 — Run PersonaPlex-7B on Google Colab Pro (recommended, no local GPU needed)

PIXI includes a ready-to-run notebook at
**[`pixi/scripts/personaplex_colab.ipynb`](pixi/scripts/personaplex_colab.ipynb)** that runs
`moshi.server` on a Colab GPU and exposes a temporary HTTPS/WSS tunnel back to PIXI.

1. Open **<https://colab.research.google.com>** and upload/open
   `pixi/scripts/personaplex_colab.ipynb`.
2. Select the GPU runtime:
   **Runtime → Change runtime type → L4 GPU** (24 GB VRAM + ~53 GB system RAM).
   > **Why L4?** PersonaPlex-7B (~15 GB weights) fits completely in L4 VRAM with
   > `USE_CPU_OFFLOAD = False` for true real-time speech while burning far fewer Colab Pro
   > compute units than an A100. A free/standard T4 runtime (15 GB VRAM / ~12.7 GB system RAM)
   > typically runs out of system RAM while loading the weights.
3. Add your Hugging Face token as a Colab Secret:
   - Click the **Key icon (Secrets)** in Colab's left sidebar.
   - Add a secret named **`HF_TOKEN`** with your `hf_...` Read token.
   - Toggle **Notebook access → ON** for this notebook.
   *(If you skip Secrets, Cell 2 will prompt securely via `getpass`.)*
4. Run the cells in order:
   - **Cell 1 (Install):** Installs `libopus-dev`, clones `https://github.com/NVIDIA/personaplex.git`,
     installs runtime dependencies (`sphn`, `einops`, `sentencepiece`, `aiohttp`, `safetensors`,
     `huggingface-hub`, `accelerate`), installs `/content/personaplex/moshi` with **`--no-deps`**
     (preserving Colab's preinstalled CUDA PyTorch instead of downgrading to `torch<2.5`), and
     downloads `cloudflared`. Confirm it prints `Setup complete! CUDA: True`.
   - **Cell 2 (Auth):** Loads `HF_TOKEN` from Colab Secrets into `os.environ['HF_TOKEN']`.
   - **Cell 3 (Start server + tunnel):** Launches `python -m moshi.server --ssl <tmp> --port 8998`,
     waits until port `8998` is listening (first run downloads ~15 GB of weights to Colab's temp
     disk; takes ~2–4 minutes), opens a Cloudflare quick tunnel, and prints:
     ```text
     ================================================================
     PASTE THIS INTO pixi/.env:
     PERSONAPLEX_URL=https://<random-subdomain>.trycloudflare.com
     ================================================================
     ```
     - **Idle Auto-Saver:** `MAX_IDLE_MINUTES = 30` automatically stops the server after 30 minutes
       of **inactivity** (activity resets the timer). Set `MAX_IDLE_MINUTES = 0` to keep it running
       without an idle cutoff.
     - **CPU Offload:** Leave `USE_CPU_OFFLOAD = False` on L4 (24 GB VRAM).
   - **Cell 4 (Stop & release GPU):** Run whenever you finish using PIXI to call
     `google.colab.runtime.unassign()` so zero Colab Pro compute units are burned in the background.

---

### Step 3 — Wire `PERSONAPLEX_URL` into `pixi/.env` and restart PIXI

1. Open `pixi/.env` and set:
   ```env
   PERSONAPLEX_ENABLED=1
   PERSONAPLEX_MODE=auto
   PERSONAPLEX_VOICE=NATF2.pt
   PERSONAPLEX_URL=https://<random-subdomain>.trycloudflare.com
   ```
   > **Note:** Cloudflare quick-tunnel URLs are ephemeral and change every time Cell 3 is
   > restarted. Whenever you start a new Colab session, paste the new `PERSONAPLEX_URL` into
   > `pixi/.env` and restart PIXI (`run.ps1`).
2. Restart PIXI via `pixi/run.cmd` or `pixi/run.ps1`.
   *(PIXI's WebSocket proxy in `pixi/app/main.py` automatically uses IPv4 `AF_INET` when
   connecting to Cloudflare tunnels to avoid Windows IPv6 handshake stalls.)*

---

### Step 4 — Optional: Local NVIDIA GPU setup (instead of Colab)

If your Windows PC has a dedicated NVIDIA CUDA GPU (16–24 GB+ VRAM):

1. Set `HF_TOKEN=hf_...` in `pixi/.env` (after accepting the license in Step 1).
2. Run the automated setup script:
   ```powershell
   cd pixi
   powershell -ExecutionPolicy Bypass -File scripts\setup_personaplex.ps1
   ```
3. Leave `PERSONAPLEX_URL` empty (or set `PERSONAPLEX_URL=https://127.0.0.1:8998`) and
   `PERSONAPLEX_PORT=8998`.

---

### Step 5 — Verification & API endpoints (human & AI-agent checklist)

Once PIXI is running, verify the setup with these endpoints:

- **Status check:** `GET http://127.0.0.1:8765/api/personaplex/status`
  - Confirms `enabled: true`, active `mode` (`"full_duplex"` when Colab/local GPU server is
    reachable, or `"lightweight"` in CPU mode), `remote_url`, and `server_reachable: true`.
- **Available voices (18 total):** `GET http://127.0.0.1:8765/api/personaplex/voices`
  - Natural female: `NATF0.pt` – `NATF3.pt`
  - Natural male: `NATM0.pt` – `NATM3.pt`
  - Expressive/varied female: `VARF0.pt` – `VARF4.pt`
  - Expressive/varied male: `VARM0.pt` – `VARM4.pt`
- **Customize a character's voice, tone, or speaking style:**
  `POST http://127.0.0.1:8765/api/personas/{persona_id}/personaplex`
  ```json
  {
    "voice": "NATF2.pt",
    "tone": "warm, expressive, witty",
    "speaking_style": "natural conversational pacing with brief pauses"
  }
  ```
- **Live speech-to-speech WebSocket proxy:** `WS ws://127.0.0.1:8765/api/personaplex/ws/{persona_id}`
  - A healthy upstream connection immediately completes the Moshi `0x00` handshake byte.
- **Unit tests:**
  ```powershell
  cd pixi
  .\.venv\Scripts\python.exe -m unittest tests.test_personaplex
  ```

---

## Decepticon: red-team and security maker

**Decepticon** is a built-in PIXI character (red hoodie, black pants, low dry voice) who
acts as an autonomous security operator. He talks to you through PIXI's normal chat and
Character Workspace UI and reuses PIXI's shared LLM provider chain; heavy execution runs
in an isolated Docker stack under `pixi/decepticon_runtime/` (git-ignored).

### What he can do

- **Red-team engagements** — give a URL, domain, host, or IP/CIDR and a goal. PIXI
  proposes an engagement with a rules-of-engagement record and runs it target-blind inside
  the Decepticon sandbox stack. Scan modes: `standard`, `deep`, `quick`, `recon`.
- **Maker mode** — build security tooling, scripts, firmware/RF/Bluetooth test devices,
  prototypes, or documentation in an internet-enabled workspace.
- **Follow-ups** — ask what was found, ask him to explain a finding in plain language,
  list/cancel engagements, or inspect/control the runtime. Recent conversation history and
  engagement records are used to resolve which engagement you mean.
- **Findings and reports** — findings and Markdown reports are written under
  `pixi/decepticon_runtime/reports/<engagement-id>/` and surfaced in PIXI.

### Safety and isolation model

- **Scope fingerprint gate is hard-enforced** in `pixi/app/decepticon/store.py` and the
  engine. An engagement cannot execute unless it carries a valid operator approval whose
  scope fingerprint still matches the current RoE. Set
  `PIXI_DECEPTICON_REQUIRE_APPROVAL=1` to require a separate manual approval step; by
  default the operator's request is standing authorization, but scope and the fingerprint
  gate are never bypassed.
- **Target-blind isolation** — the only host folder bind-mounted into the sandbox and
  langgraph containers is `pixi/decepticon_runtime/workspace/` (engagement folders only).
  PIXI's source, `.env`, SQLite database, models, avatars, and personal files are never
  mounted into the containers.
- **Single credential path** — the stack calls PIXI's loopback OpenAI-compatible proxy
  (`/api/decepticon/v1`) with a generated bearer token, so it never stores a second copy of
  your provider keys.
- Red-team sandboxes are network-isolated; maker mode is internet-enabled, so use it only
  for work you are authorized to do.

### Runtime layout and lifecycle

| Path / endpoint | Purpose |
| --- | --- |
| `pixi/decepticon_runtime/repo/` | Clone of upstream `BitterSecurity/Decepticon` (`main`, tracked with one-step rollback) |
| `pixi/decepticon_runtime/workspace/` | Engagement workspaces — the only folder mounted into containers |
| `pixi/decepticon_runtime/engagements/`, `reports/`, `maker/` | PIXI-side engagement records, findings/reports, maker workspaces |
| `pixi/decepticon_runtime/compose.pixi.yml`, `.env`, `llm_token.txt` | Generated lightweight compose file, stack secrets, proxy token |
| `GET /api/decepticon/status` | Docker availability, repo/commit, stack state, `public_web_image` |
| `POST /api/decepticon/runtime/up`, `/down`, `/update` | Start, stop, or update the stack from PIXI |
| `pixi/scripts/create_decepticon.py` | Recreate the Decepticon persona and sprites (does not start Docker) |

`pixi/run.ps1` starts the stack automatically at launch (set
`PIXI_DECEPTICON_AUTOSTART=0` to disable). On first run it installs/starts Docker
Desktop, clones Decepticon, writes the generated `.env`/compose, builds the sandbox image
`decepticon-sandbox-pixi:latest`, builds the public-web image
`decepticon-public-web:local` (one-time Rust build; `web_search`/`web_fetch` need it, and
a failed build is non-fatal), starts the containers, and waits for the OpenShell gateway
and langgraph server. The stack keeps only postgres, neo4j, sandbox, the OpenShell
gateway, langgraph, and a tiny TCP bridge named `litellm` that forwards to PIXI.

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
6. **Docker Desktop** — required for Decepticon's isolated red-team/maker stack. Install
   from <https://www.docker.com/products/docker-desktop/> (or
   `winget install -e --id Docker.DockerDesktop`), launch it once, accept the WSL 2
   prompt, and wait until the engine is running. `run.ps1` also tries to install and
   start it for you.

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
- installs the NVIDIA NOCA runtime and a virtual second monitor (Monitor 2)
- installs/starts Docker Desktop when available, prepares the Decepticon stack
  (`pixi/decepticon_runtime/`), and builds its two local images (first run only)
- starts the FastAPI backend (which also supervises the WhatsApp WebSocket bridge)
- opens the PIXI desktop window with Electron

On later runs it starts much faster. To stop PIXI, close the desktop window.
Before the first launch, copy `pixi/.env.example` to `pixi/.env` and add any provider keys
you have (see [Configuration](#configuration)); PIXI also starts with defaults if
`pixi/.env` is absent, and you can add keys later.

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

### 5) AI-agent setup runbook (for a non-technical person)

Give this whole block to any AI coding agent that has PowerShell access on the Windows
PC. It contains the complete setup. **Never delete or overwrite** existing `pixi/.env`,
`pixi/data/`, `pixi/avatars/`, or `pixi/decepticon_runtime/.env`, `llm_token.txt`,
`compose.pixi.yml` — they may hold the user's private data and generated secrets.

**Goal:** PIXI 9.0.0 is installed in the repo folder containing this README, its backend
is healthy on `http://127.0.0.1:8765`, the desktop window opens, and Decepticon's Docker
stack is running with both local images built.

**Step 0 — check what exists (never reinstall blindly):**

```powershell
git --version; node --version; npm --version; opencode --version
py -3.12 --version
docker --version
Test-Path pixi\.venv\Scripts\python.exe
Test-Path pixi\node_modules\electron\dist\electron.exe
```

**Step 1 — install missing prerequisites (one command per missing tool):**

```powershell
winget install -e --id Git.Git --accept-package-agreements --accept-source-agreements
winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
winget install -e --id OpenJS.NodeJS.LTS --accept-package-agreements --accept-source-agreements
winget install -e --id Docker.DockerDesktop --accept-package-agreements --accept-source-agreements
```

- **OpenCode CLI** is not installed by winget: open <https://opencode.ai>, install it for
  Windows, then reopen PowerShell and confirm `opencode --version`. If PIXI later reports
  `opencode is not installed or not on PATH`, this is the only missing piece.
- Python must be 3.11 or 3.12 (tick **Add Python to PATH**). Avoid Python 3.14.
- After installing Docker Desktop, launch **Docker Desktop** once, accept the service
  agreement / WSL 2 prompt, and wait until it says **Engine running**. If Windows asks to
  reboot or sign out, tell the user and continue after they sign back in.
- If `py -3.12` still says "not found", reopen PowerShell or use
  `%LOCALAPPDATA%\Programs\Python\Python312\python.exe`.

**Step 2 — prepare `pixi/.env` without destroying an existing one:**

```powershell
cd pixi
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Ask the user for any provider keys they already have (`GROQ_API_KEY` is the default
direct key; `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `NVIDIA_API_KEY`, `KILO_API_KEY` are
optional). Put them into `pixi/.env` — never print or commit `.env` — replacing the
`YOUR_API_KEY_HERE` / `YOUR_WHATSAPP_NUMBER_HERE` placeholders. PIXI's free model chain
also works after `opencode auth login` (or keys imported into OpenCode). Decepticon needs
**no extra keys**: it uses PIXI's provider chain through `/api/decepticon/v1`.

**Step 3 — one-click launch (use this instead of manual `uvicorn` for a non-technical
user):**

```powershell
cd <repo-root>\pixi
.\run.cmd
```

`run.cmd` calls `run.ps1`, which installs anything still missing (`.venv`,
`requirements.txt`, `node_modules`, NOCA runtime, virtual second monitor, Docker
Desktop/engine, Decepticon stack and images) and then opens the app. First run can take
10–30 minutes because of Python packages, Electron, NOCA, the Decepticon repo clone, and
the two Docker image builds. Keep the window open and explain the progress lines to the
user.

**Step 4 — verify everything before handing over:**

```powershell
# wait up to ~2 minutes after Electron opens
(Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8765/api/health).Content
(Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8765/api/decepticon/status).Content
docker images --format "{{.Repository}}:{{.Tag}}"
docker ps --format "{{.Names}} {{.Status}}"
```

If the app has a voice/PIN lock, `/api/decepticon/status` answers
`{"ok":false,"error":"Locked. Unlock with your voice or PIN."}`. That is not a setup
failure: unlock PIXI in the desktop window first (or check the status inside the app), then
retry with the token the unlocked UI uses (`X-Pixi-Token`). `/api/health` never requires the
lock.

Success looks like:

- `/api/health` returns `"app":"PIXI"` and `"version":"9.0.0"` (HTTP 200).
- `/api/decepticon/status` returns `"docker_available":true`, `"stack_up":true`, and
  `"public_web_image":true`.
- `docker images` lists `decepticon-sandbox-pixi:latest` and
  `decepticon-public-web:local`.
- `docker ps` shows the `pixi-*` Decepticon containers running.
- The PIXI desktop window is open; **Character Workspace** shows the **Decepticon**
  character with the red hoodie avatar.

**Step 5 — recovery:**

- If the Decepticon stack is not up, run from `pixi/`:

  ```powershell
  .\.venv\Scripts\python.exe -c "from app.decepticon import runtime; import sys; r=runtime.up(progress=print); print(r['ok']); sys.exit(0 if r['ok'] else 1)"
  ```

- If Docker is still starting, wait 1–2 minutes and retry; the first cold start of the
  OpenShell gateway takes about 40 seconds.
- If `public_web_image` is `false` but everything else is up, the public-web build failed
  (often no network or low disk). Rebuild it with:

  ```powershell
  docker build -t decepticon-public-web:local -f decepticon_runtime\repo\containers\public-web.Dockerfile decepticon_runtime\repo
  ```

  `web_search`/`web_fetch` stay unavailable until it exists; bash and scanning still work.
- Do not reset the user's data to fix setup problems: keep `pixi/data/`, `pixi/.env`,
  `pixi/avatars/`, and `pixi/decepticon_runtime/.env` intact.

### 6) Optional: Freefall desktop automation runtime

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

### Visual intelligence & identity investigation (optional)

```env
# Shared media library root (date folders YYYY/MM/DD/images|videos; git-ignored)
PIXI_MEDIA_DIR=pixi/media

# Real-time visual context (browser sampling FPS, server work intervals in seconds)
PIXI_VISION_PROCESS_FPS=2.0
PIXI_VISION_OBJECT_INTERVAL=1.0
PIXI_VISION_FACE_INTERVAL=0.75
PIXI_VISION_MOTION_INTERVAL=0.25
PIXI_VISION_CONTEXT_TTL=30
PIXI_VISION_FRAME_HISTORY=12
# On-demand camera: the assistant decides semantically when it needs live sight;
# it asks the connected view to open the shared camera, waits for a fresh frame
# and releases the camera again after the idle window.
PIXI_VISION_ON_DEMAND=1
PIXI_VISION_ACTIVATION_TIMEOUT=7
PIXI_VISION_LIVE_FRESH_SEC=4
PIXI_VISION_ASSISTANT_IDLE_SEC=45

# Unknown-face internet investigation: OFF by default and also requires
# explicit user consent in Settings. Local YuNet + SFace recognition works offline.
PIXI_IDENTITY_INVESTIGATION_AUTO=0
# Optional visual-search providers (at most one is needed; failures are graceful)
PIXI_GOOGLE_VISION_API_KEY=
PIXI_BING_VISUAL_SEARCH_KEY=
PIXI_SERPAPI_KEY=
```

Local face recognition always runs first and never needs a key. Only when a face is
locally **unknown**, consent is enabled and at least one provider key is configured does
PIXI run a cached, rate-limited public visual search and classify the result as
`ONLINE_CANDIDATE` (single source / low confidence) or `ONLINE_CORROBORATED` (multiple
independent public domains). Candidates are always labelled unconfirmed and are never
proof of identity. Teaching a person's face for recognition requires explicit
authorization.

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
automatically on startup with a WAL-safe backup written before structural changes.
Since Version 7.0.0, PIXI also learns memories automatically from conversation,
imports memory-worthy Google Calendar events, tracks companion growth in schema v5
`companion_growth`, and runs periodic reflection. LLM-backed memory/background
tasks use the same `background`/`OPENCODE_MODEL`/`OPENCODE_MODELS` fallback chain as
the main brain, with automatic rollover on unavailable free models (see
`grok.py`, `memory.py` and [CHANGELOG.md](CHANGELOG.md)).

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

### NVIDIA PersonaPlex (personas, voices & optional GPU speech-to-speech)

```env
# Enable PersonaPlex persona/voice engine (1 = on, 0 = off)
PERSONAPLEX_ENABLED=1

# auto = lightweight CPU mode by default, auto-upgrades to full-duplex GPU
# speech-to-speech whenever PERSONAPLEX_URL or local :8998 is reachable
PERSONAPLEX_MODE=auto

# Default voice prompt (NATF0-3, NATM0-3, VARF0-4, VARM0-4)
PERSONAPLEX_VOICE=NATF2.pt

# Optional: remote Colab tunnel or local moshi.server URL
# PERSONAPLEX_URL=https://<your-tunnel>.trycloudflare.com
# PERSONAPLEX_PORT=8998

# Optional: Hugging Face Read token (only needed when running 7B weights locally;
# for Colab, store HF_TOKEN in Colab Secrets instead)
# HF_TOKEN=
```

See [NVIDIA PersonaPlex — Personas, Voices & Google Colab GPU Setup](#nvidia-personaplex--personas-voices--google-colab-gpu-setup)
for the complete step-by-step Hugging Face token and Google Colab L4 notebook walkthrough.

### Decepticon (red-team & maker runtime)

```env
# Auto-start the isolated Decepticon Docker stack when run.ps1 launches PIXI (default on)
PIXI_DECEPTICON_AUTOSTART=1

# Require a separate manual approval before an engagement executes (default 0 = the
# operator request is standing authorization; the scope fingerprint gate is always enforced)
PIXI_DECEPTICON_REQUIRE_APPROVAL=0

# Optional custom runtime folder (default pixi/decepticon_runtime)
# PIXI_DECEPTICON_RUNTIME=
```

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
   a destination, start navigation, talk to PIXI, or connect a phone from the menu.
8. Open **Character Workspace** and talk to **Decepticon** (click his desk or chat with
   him): give him a target you are authorized to test (for example
   "scan https://example.com and tell me what's exposed"), ask him to explain findings in
   plain language, or ask him to build a security script. His chat and thought bubbles
   hover above his head and follow him as he moves around the office.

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

### Decepticon runtime

```powershell
# Status only (Docker availability, commit, stack_up, public_web_image).
# When app lock is on, unlock PIXI first and pass the UI token as X-Pixi-Token.
(Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8765/api/decepticon/status).Content

# Start / stop / update the stack from PIXI
Invoke-WebRequest -Method Post -UseBasicParsing http://127.0.0.1:8765/api/decepticon/runtime/up
Invoke-WebRequest -Method Post -UseBasicParsing http://127.0.0.1:8765/api/decepticon/runtime/down
Invoke-WebRequest -Method Post -UseBasicParsing http://127.0.0.1:8765/api/decepticon/runtime/update

# Stack logs (run from pixi/)
docker compose -f decepticon_runtime\compose.pixi.yml --env-file decepticon_runtime\.env -p pixi logs --tail=120 langgraph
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
Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8765/api/decepticon/status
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

### Docker Desktop or the Decepticon stack is not running
- Check `http://127.0.0.1:8765/api/decepticon/status`: `docker_available`, `stack_up`, and
  `public_web_image` should all be `true`.
- Open **Docker Desktop** and wait until it says **Engine running**, then retry
  `POST /api/decepticon/runtime/up` or restart PIXI with `run.cmd`.
- The first start pulls/builds images and initializes the OpenShell gateway; cold starts
  can take a few minutes. Use the Decepticon logs command under
  [Useful commands](#useful-commands) to inspect langgraph.
- If the public-web image failed to build, `web_search`/`web_fetch` will fail while
  scanning/bash still work; rebuild `decepticon-public-web:local` as shown in the
  [AI-agent setup runbook](#5-ai-agent-setup-runbook-for-a-non-technical-person).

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
├─ CHANGELOG.md                    ← version history
├─ LICENSE
└─ pixi/
   ├─ app/                         ← FastAPI backend
   │  ├─ main.py                   ← HTTP + WebSocket API, WhatsApp pipeline, startup
   │  ├─ agent.py                  ← brain: decider orchestration, sessions, manager/director, workers, models
   │  ├─ orchestrator.py           ← central request coordination: categories, plans, persisted lifecycle, approvals, specialists, verification
   │  ├─ monitor.py                ← proactive background monitoring: deterministic checks, dedupe, quiet hours, autonomy, startup briefing
   │  ├─ tools.py                  ← PC tool dispatch, approvals, verification integration + audit, cleanup loop
   │  ├─ verification.py           ← independent outcome verification, redaction/fingerprints, PIN/phrase confirmation, voice replay guard
   │  ├─ db.py                     ← SQLite storage (personas, turns, memories, tasks, audit, companion growth), versioned migrations (schema v5) + backups
   │  ├─ memory.py                 ← transcript sessions, categories/provenance, hybrid recall, contradictions, intentions, compact context, automatic extraction, calendar import, growth/maturity, reflection
   │  ├─ embeddings.py             ← optional local Sentence Transformers + built-in offline hashing embedding fallback
   │  ├─ characters.py             ← character generation (art, poses, persona)
   │  ├─ decepticon/               ← Decepticon conversational brain, OpenAI proxy, isolated Docker runtime, engagements, findings, store
   │  ├─ personaplex.py            ← NVIDIA PersonaPlex persona/voice engine, per-user profiles, Colab WS proxy
   │  ├─ noca.py / noca_provider.py ← NVIDIA NOCA Monitor 2 automation supervisor + multi-provider model-chain proxy
   │  ├─ web_search.py             ← free zero-API-key DuckDuckGo + Wikipedia live web search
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
   ├─ visual_intelligence/         — NEW shared visual service: types, store (media/memory/investigations), camera state machine, pipeline, identity, investigation, service facade, router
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
   ├─ vision-core.js            — NEW shared browser camera stream, 2 Hz sampler, recording state machine, capture/upload, media client
   ├─ vision-main-ui.js         — NEW main-app capture/record buttons, timer badge, media library modal, chat media cards, camera setting
   │  ├─ hud.png                   ← AR HUD visor/chin frame overlay
   │  └─ pixi_profile.png          ← PIXI logo
   ├─ decepticon_runtime/          ← isolated Decepticon stack clone, workspace, reports, generated secrets (git-ignored)
   ├─ avatars/decepticon/          ← generated Decepticon avatar sprites
   ├─ freefall_runtime/            ← upstream Freefall virtualenv (git-ignored)
   ├─ scripts/                     ← helper scripts
   ├─ data/                        ← local runtime data (git-ignored)
   │  ├─ app_catalog.json          ← application ribbon catalogue for automation app selection
   │  ├─ freefall/                 ← Freefall app data + screenshots
   │  ├─ freefall_runs/            ← Freefall run logs and artifacts
   │  └─ session_context/<key>/    ← generated rules.md + context.md per brain session
   ├─ tests/                       — unit tests (action safety, AR vision, visual intelligence, monitor, memory, orchestrator, voice, decepticon)
   ├─ media/                       — shared media library (YYYY/MM/DD/images|videos; git-ignored, contents never committed)
   ├─ requirements.txt
   ├─ package.json                 ← Electron + WhatsApp bridge dependencies
   ├─ run.cmd / run.ps1            ← Windows launcher
   └─ .env.example
```

---

## Version

**Current PIXI version: 9.1.0** (released 2026-12-31)

- Local-first desktop AI companion for Windows
- License: MIT (see `LICENSE`)
- Complete version history from Version 1.0.0 onward: [CHANGELOG.md](CHANGELOG.md)
