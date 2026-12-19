<p align="center">
  <img src="pixi/static/pixi_profile.png" alt="PIXI" width="140" />
</p>

<h1 align="center">PIXI — Personal Interactive eXpression Interpreter</h1>

<p align="center">
  A local-first AI desktop companion for Windows with multi-character brains,<br/>
  a real desktop app ribbon, whole-PC control, voice, and WhatsApp.
</p>

<p align="center">
  <img alt="Version" src="https://img.shields.io/badge/version-4.1.0-6366f1" />
  <img alt="Platform" src="https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0ea5e9" />
  <img alt="Backend" src="https://img.shields.io/badge/backend-FastAPI-009688" />
  <img alt="Desktop" src="https://img.shields.io/badge/desktop-Electron-47848f" />
  <img alt="Brain" src="https://img.shields.io/badge/brain-OpenCode%20CLI-111827" />
  <img alt="License" src="https://img.shields.io/badge/license-MIT-green" />
</p>

---

## Table of Contents

1. [What is PIXI?](#what-is-pixi)
2. [What's new in Version 4.1.0](#whats-new-in-version-410)
3. [The PIXI brain — how it thinks](#the-pixi-brain--how-it-thinks)
4. [Sessions — one independent brain per role and character](#sessions--one-independent-brain-per-role-and-character)
5. [How a message flows end-to-end](#how-a-message-flows-end-to-end)
6. [Features](#features)
7. [Install & run on Windows](#install--run-on-windows)
8. [Configuration](#configuration)
9. [First run](#first-run)
10. [Useful commands](#useful-commands)
11. [Troubleshooting](#troubleshooting)
12. [Project layout](#project-layout)
13. [Version](#version)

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
- **A routing decider.** A dedicated decider brain classifies every input (WhatsApp,
  Spotify, PC control, task, chat, visual) before anything runs.
- **A manager that delegates.** The manager character decides whether to reply itself
  or hand an action task to the best available character worker.
- **Real desktop presence.** The Electron shell opens inside a native Windows window,
  embeds launched apps inside the "Your World" panel, and drives the whole PC through
  Agent S3 / Freefall.
- **Multiple input channels.** The PIXI UI, voice, and the WhatsApp group named
  `PIXI` all feed the same brain.

---

## What's new in Version 4.1.0

### 🧠 Session-per-character brain architecture
- Every role and every character now runs in its **own isolated OpenCode session**:
  decider, visual, manager director, and one worker session per character.
- Each session gets generated `rules.md` and `context.md` files under
  `pixi/data/session_context/<session-key>/`.
- Manager delegates action tasks to character workers; workers keep a queue so two
  tasks never race on the same character session.

### 🖥️ Embedded app ribbon in "Your World"
- Launching an app from the new application ribbon embeds it inside the world panel.
- The world panel smoothly morphs to half-screen width while the app opens; the orb
  hides and the media player stays visible.
- Embedded windows are clipped to exactly the app box with a native `SetWindowRgn`
  region, even for apps that enforce minimum sizes (Office, Steam, Chromium apps).
- Maximize / Close overlay toolbar; UWP/MSIX apps gracefully fall back to a normal
  window.
- Ribbon cleaned up: terminals, command prompts, PowerShell consoles, duplicate
  Outlook/Skype entries, Spotify, Snipping Tool and other clutter removed. PIXI
  handles shell/terminal work itself through OpenCode.

### 🌤️ Weather widget fixed in the Electron app
- Main-process geolocation fallback (three IP providers, 1-hour cache) so the topbar
  weather works even when renderer geolocation is unavailable.
- Cached temperature renders at boot and is kept on transient network failures.

### ⚡ Leaner model handling
- Removed startup/background model pings and pre-warming. The active OpenCode model
  only rolls to the next model in the chain on a real failure.

### 💬 WhatsApp group listener fixed
- Bridge now listens on WhatsApp's `message_create` event, so messages you send from
  your own linked phone in the `PIXI` group are handled (they are `fromMe` and never
  fire `message`).
- PIXI's own replies are still filtered out, and ignored group names are logged once
  to make misnamed groups easy to spot.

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

    W1 --> RT["Worker runtime<br/>OpenCode tools · Spotify · WhatsApp · Agent S3 / Freefall"]:::gateway
    W2 --> RT
    W3 --> RT
    W4 --> RT
    RT --> OUT["Task progress + final result<br/>streamed to the PIXI UI"]:::reply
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
                OpenCode tools · Agent S3 / Freefall · WhatsApp · Spotify
```

### The rules of the brain

| Rule | What it means in code |
| --- | --- |
| **The decider only classifies.** | `agent.decide_route(text)` returns one of `whatsapp`, `spotify`, `pc_control`, `task`, `chat`, `visual` using the hard-coded `_DECIDER_RULES` + `_PIXI_CONNECTIONS`. |
| **Direct channels stay direct.** | WhatsApp and Spotify commands are handled by their bridges/APIs — never through screen control. |
| **Only the manager delegates.** | `agent.respond()` checks `is_manager(main)`. Other characters simply reply in their own persona and session. |
| **The manager does not do delegated work.** | The Director prompt (`_director_decide`) returns `{action, target, task, reply}`. For `assign`, the manager picks a teammate and enqueues the task. |
| **One worker lane per character.** | `_CHAR_BUSY[pid]` claims a character immediately; concurrent assignments go to `_CHAR_QUEUES[pid]` so two tasks never race on the same session. |
| **Workers report back.** | `_run_character_task` streams steps/progress through `_task_heartbeat` and returns a final reply; the result is shown in the PIXI task panel. |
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
    participant D as Decider session
    participant Direct as Direct handler
    participant M as Manager (Director session)
    participant W as Character worker (own session)
    participant DB as SQLite memory

    rect rgb(224, 242, 254)
        Note over U,Direct: Example 1 — "Tell Ali I'll be late"
        U->>UI: message
        UI->>D: POST /api/route
        D-->>UI: WHATSAPP
        UI->>Direct: route = whatsapp
        Direct-->>U: sent via WhatsApp bridge + reply
    end

    rect rgb(237, 233, 254)
        Note over U,W: Example 2 — "Research this and write a summary"
        U->>UI: message
        UI->>D: POST /api/route
        D-->>UI: TASK
        UI->>M: POST /api/chat (route = task)
        M->>DB: load manager persona + director context
        M->>M: decide reply or assign
        M->>W: enqueue task (free worker, otherwise queue)
        W->>DB: load worker persona + session context
        W->>W: perform task with tools
        W-->>UI: live progress steps
        W-->>UI: final reply in character voice
    end

    rect rgb(220, 252, 231)
        Note over U,W: Example 3 — PC control ("Open Notepad and type ...")
        U->>UI: message
        UI->>D: POST /api/route
        D-->>UI: PC_CONTROL
        UI->>M: POST /api/chat (route = pc_control)
        M->>W: assign to best free worker
        W->>W: Agent S3 / Freefall drives mouse + keyboard
        W-->>UI: progress overlay + result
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
| **Decider routing** | Six routes (`whatsapp`, `spotify`, `pc_control`, `task`, `chat`, `visual`) with hard-coded connections and model fallback. |
| **Manager & workers** | Manager character delegates action tasks to the most suitable free teammate; per-character task queues with live progress in the UI. |
| **App ribbon & embedding** | Launch desktop apps directly inside the "Your World" panel; smooth morph to half-screen width, native window clipping, maximize/close controls, UWP fallback, and a curated app list. |
| **Whole-PC control** | Agent S3 / Freefall runtime drives mouse, keyboard, and apps, with a breathing screen border + Drop cursor overlay. |
| **WhatsApp** | Listen to the `PIXI` group, send messages/contacts, schedule messages, and receive replies back in the group. |
| **Spotify** | Playback, playlists, loop/shuffle and implicit music commands via the Spotify Web API. |
| **Visuals** | Vega generates interactive HTML visuals in a dedicated visual session. |
| **Voice & face** | Optional microphone, speaker voiceprint gate, voice mood detection, and face enrollment. |
| **Local data** | SQLite database for personas, turns, memories, schedules, user profile, perceptions and relationships. |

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
FREEFALL_PROVIDER=openrouter:google/gemini-3.1-flash-lite
FREEFALL_MAX_TURNS=10
FREEFALL_TIMEOUT=360
```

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

Notes:
- Voice/face features are optional and depend on your local hardware.
- UWP/MSIX apps cannot be reparented into another window on Windows, so PIXI opens
  them as a normal window instead.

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
   │  ├─ agent.py                  ← brain: decider, sessions, manager/director, workers, models
   │  ├─ tools.py                  ← PC tool dispatch + cleanup loop
   │  ├─ db.py                     ← SQLite storage (personas, turns, memories, settings)
   │  ├─ memory.py                 ← transcript sessions + memory recall/chunking
   │  ├─ characters.py             ← character generation (art, poses, persona)
   │  ├─ whatsapp.py               ← WhatsApp actions, directory merge, schedules
   │  ├─ whatsapp_ws_server.py     ← WebSocket relay between UI, bridge and agent
   │  ├─ whatsapp_bridge.js        ← Node bridge (whatsapp-web.js + WebSocket)
   │  ├─ whatsapp_bridge.py        ← Python supervisor for the Node bridge
   │  ├─ whatsapp_worker.py        ← legacy screen-based worker (not the WS channel)
   │  ├─ spotify.py                ← Spotify Web API control
   │  ├─ agent_s.py / overlay.py   ← whole-PC control + screen overlay
   │  ├─ freefall.py               ← Freefall computer-use runner
   │  ├─ voice.py / face.py / mood.py
   │  ├─ media.py / google.py / grok.py
   │  └─ config.py                 ← paths, env settings, VERSION
   ├─ electron/                    ← desktop shell
   │  ├─ main.js                   ← window lifecycle, IPC, app list, embed helper, weather location
   │  ├─ preload.js                ← safe renderer bridge (window.pixiDesktop)
   │  ├─ embed_app.ps1             ← native SetParent embedding + window region clipping
   │  └─ list_apps.ps1             ← Start-menu app enumeration + ribbon filters
   ├─ static/                      ← UI (no build step)
   │  ├─ index.html
   │  ├─ style.css                 ← layout, morph animation, app overlay
   │  ├─ app.js                    ← UI, world app embedding, weather, ribbon, tasks
   │  └─ pixi_profile.png          ← PIXI logo
   ├─ freefall_runtime/            ← vendored Freefall runtime (git-ignored)
   ├─ scripts/                     ← helper scripts
   ├─ data/                        ← local runtime data (git-ignored)
   │  └─ session_context/<key>/    ← generated rules.md + context.md per brain session
   ├─ requirements.txt
   ├─ package.json                 ← Electron + WhatsApp bridge dependencies
   ├─ run.cmd / run.ps1            ← Windows launcher
   └─ .env.example
```

---

## Version

**PIXI Version: 4.1.0**

- Local-first desktop AI companion for Windows
- License: MIT (see `LICENSE`)
