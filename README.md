# PIXI (Version 4.0.0) — Setup Guide

This guide explains how to set up and run **PIXI** on a Windows PC, even if you are not technical.  
If you are using an AI assistant to help you, you can give it this file and say: *"Follow SETUP.md to install and run PIXI on my Windows PC."*

---

## What is PIXI?

PIXI is a local AI desktop companion that runs on your Windows computer.

- It has a local web UI (opens in your browser).
- It can chat as different characters/personas (Pixi, Atlas, Nova, Mira, Vega).
- It can remember things, run tools, and help with PC tasks.
- It uses **OpenCode CLI** as the main AI brain (with model fallback).
- Your local PIXI data (database, uploads, voice/face data, screenshots, `.env`) stays on your machine and is git-ignored.

Project folder to run: `pixi/`

---

## What's new in Version 4.0.0

### Freefall whole-PC control (wired end-to-end)
PIXI now controls your whole Windows PC through **Freefall** (open-source computer-use agent, MIT licensed, vendored in `pixi/freefall_runtime/`).

- `/api/control/start`, `/api/control/stop`, `/api/control/state` endpoints drive Freefall live control (mouse, keyboard, app open, typing, scrolling).
- PC tasks asked in chat are auto-routed to Freefall (open Notepad/Calculator/WhatsApp, type text, click, save files, etc.) and shown in the PIXI task panel.
- When Freefall is controlling the PC, a native Windows overlay renders:
  - A slowly breathing border around the controlled screen (color matches the Freefall Drop cursor — orange canopy gradient).
  - A Freefall-style "Drop" cursor slightly larger than the real cursor, tracking the pointer exactly.
- The overlay is click-through, topmost, no-activate, and excluded from screen capture — it never blacks out or darkens your screen.

### WhatsApp "PIXI" group listener
PIXI can be instructed via WhatsApp. A background worker monitors **only** the WhatsApp group named **PIXI**:

- Your messages sent to the PIXI WhatsApp group are treated as PIXI inputs; PIXI replies back to that same group.
- PIXI's own messages are never treated as input (tracked via last-seen state; never processed twice).
- Status endpoint: `GET /api/whatsapp/status`.
- The worker starts automatically with `run.cmd` and with the server.

### Your WhatsApp number
- Your WhatsApp contact number is saved in `pixi/.env` as `WHATSAPP_NUMBER` (placeholder in `pixi/.env.example`). All future PIXI updates go to this number.

### User data in SQLite (`pixi/data/pixi.db`)
Everything about you and your characters lives in the SQLite database:

- **User profile** — name, preferred address, pronouns, location, language (`/api/user/profile`).
- **Character perceptions** — what each character thinks of you (`/api/user/perceptions`).
- **Relationships** — relationship type, closeness, trust level per character (`/api/user/relationships`).
- **User memories** — chunked durable memories about you (`/api/user/memories`).
- Existing `memories`, `turns`, `sessions`, `personas`, `tool_runs`, `approvals` tables unchanged.

### Favicon
PIXI now has a favicon (`pixi/static/favicon.png`) and an Apple Touch icon (`pixi/static/apple-touch-icon.png`).

---

## 1) What you need (install these first)

### Required
1. **Windows 10 or Windows 11**
2. **Python 3.11 or 3.12** (recommended: 3.12)
   - Download: https://www.python.org/downloads/
   - During install, check **"Add Python to PATH"**
   - Avoid Python 3.14 for this project (some dependencies may fail to build).
3. **OpenCode CLI** (required for PIXI's AI brain)
   - PIXI calls the `opencode` command from your terminal/PATH.
   - Install OpenCode using the official instructions for your system: https://opencode.ai
   - After install, confirm it works:
     ```powershell
     opencode --version
     ```
4. **Git** (to clone/download the repo)
   - https://git-scm.com/downloads
5. **A web browser** (Chrome / Edge recommended)

### Optional (only if you use these features)
- **Microphone** (for voice input / voice features)
- **Webcam** (for face capture/enrollment)
- **Google account setup** (optional; PIXI can launch a guided Google setup helper on first boot)
- **WhatsApp Desktop** (required for the WhatsApp "PIXI" group listener)

---

## 2) Get the project

Open **PowerShell** and run:

```powershell
git clone https://github.com/muhammadpriv001/PIXI.git
cd PIXI
```

If you already have the folder, just open PowerShell in the project folder.

---

## 3) Easiest way to run (recommended)

1. Open the `pixi` folder.
2. Double-click **`run.cmd`** (or right-click `run.ps1` -> Run with PowerShell).

What it does automatically on first run:
- creates a Python virtual environment (`pixi/.venv`)
- installs dependencies from `pixi/requirements.txt`
- starts the **WhatsApp "PIXI" group listener** in the background
- starts the PIXI server (which also starts the WhatsApp worker)
- opens the browser at: **http://127.0.0.1:8765**

On later runs, it starts much faster.

To stop PIXI: close the PIXI console window.

---

## 4) Manual setup (if you prefer commands)

Open PowerShell in the repo and run:

```powershell
cd pixi

# Create virtual environment (Python 3.12 preferred)
py -3.12 -m venv .venv
# If py launcher is not available, use:
# python -m venv .venv

# Activate the virtual environment
.\.venv\Scripts\Activate.ps1

# Upgrade pip
python -m pip install --upgrade pip

# Install required Python packages
pip install -r requirements.txt

# Start PIXI
python -m uvicorn app.main:app --host 127.0.0.1 --port 8765
```

Then open this in your browser:

```text
http://127.0.0.1:8765
```

---

## 5) Configure PIXI (optional but useful)

PIXI reads environment variables from `pixi/.env` (if present).  
You can copy the example file and edit it:

```powershell
cd pixi
copy .env.example .env
```

### Common `.env` settings

```env
# Server
PIXI_HOST=127.0.0.1
PIXI_PORT=8765

# Session/token lifetime (seconds)
PIXI_TOKEN_TTL=3600

# Max tool steps per request
PIXI_MAX_STEPS=8

# WhatsApp contact number (with country code) for PIXI updates
WHATSAPP_NUMBER=+923490704392

# WhatsApp group name that PIXI listens to
WHATSAPP_GROUP=PIXI

# WhatsApp poll interval in seconds
WHATSAPP_POLL_INTERVAL=20
```

### Freefall whole-PC control settings

```env
FREEFALL_PROVIDER=openrouter:google/gemini-3.1-flash-lite
FREEFALL_MAX_TURNS=10
FREEFALL_TIMEOUT=360
```

### OpenCode model settings (main AI brain)

PIXI uses OpenCode CLI and a model fallback chain. Defaults are already configured in code, but you can override with environment variables:

```env
# Preferred model (tried first)
OPENCODE_MODEL=groq/openai/gpt-oss-20b

# Comma-separated fallback chain (tried in order)
OPENCODE_MODELS=groq/openai/gpt-oss-20b,groq/openai/gpt-oss-120b,groq/qwen/qwen3.8-27b,opencode/deepseek-v4.1-flash-free,opencode/iceman-free,opencode/nemotron-3.5-super-vl-free,opencode/flint-v1.1-free,opencode/muse-ember-1.1-free,opencode/mimo-v2.6-flash-free,opencode/hy4-flash-free,opencode/subq-savant-1.4-free,opencode/nemotron-3.5-lightning-free,opencode/tidepool-alpha-free

# Cooldown (seconds) before retrying a model marked unavailable/rate-limited
OPENCODE_MODEL_COOLDOWN=1800
```

> Tip: If a free OpenCode model quota is exhausted, PIXI will try the next model in the chain. If the whole free gateway quota is exhausted, you may need to wait for reset or connect a provider/subscription in OpenCode.

---

## 6) First run inside the app (quick)

When PIXI opens in the browser:
- Complete the first-time setup wizard (character, optional voice/face, etc.)
- Start chatting
- Use **Character Workspace** to see characters working
- Use **Settings** to set your user profile (name, preferred address, pronouns, location)
- Use **/api/user/profile**, **/api/user/perceptions**, **/api/user/relationships**, **/api/user/memories** to manage your data
- Send instructions in the **PIXI WhatsApp group** to control PIXI via WhatsApp

Notes:
- Voice/face features are optional.
- Some features depend on your local permissions and installed tools.

---

## 7) Useful commands (copy/paste)

### Start (manual)
```powershell
cd PIXI\pixi
.\.venv\Scripts\Activate.ps1
python -m uvicorn app.main:app --host 127.0.0.1 --port 8765
```

### Install/update dependencies
```powershell
cd PIXI\pixi
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### Check OpenCode CLI
```powershell
opencode --version
```

---

## 8) Troubleshooting

### "Python was not found"
- Install Python 3.11/3.12 from python.org
- Make sure **Add to PATH** was selected
- Reopen PowerShell and try again

### `pip install` fails
- Confirm you are using Python 3.11/3.12 (not 3.14)
- Run:
  ```powershell
  python -m pip install --upgrade pip
  pip install -r requirements.txt
  ```

### "opencode is not installed or not on PATH"
- Install OpenCode CLI (https://opencode.ai)
- Restart PowerShell/terminal after install
- Verify:
  ```powershell
  opencode --version
  ```

### PIXI opens but replies fail with model/quota errors
- This usually means the OpenCode free gateway quota/rate limit was reached.
- PIXI will automatically try fallback models.
- If all free models are limited, wait for reset or connect a provider/subscription in OpenCode.

### Port already in use (8765)
- Close the existing PIXI window/process, or run on another port:
  ```powershell
  python -m uvicorn app.main:app --host 127.0.0.1 --port 8766
  ```
  Then open `http://127.0.0.1:8766`

### WhatsApp listener not responding
- Make sure WhatsApp Desktop is installed and logged in.
- Confirm the group name is exactly `PIXI` (check `WHATSAPP_GROUP` in `.env`).
- Check `GET /api/whatsapp/status` for running state.

---

## 9) Project layout (quick)

```text
PIXI/
  README.md                 <- this setup guide
  pixi/
    app/                  <- backend (FastAPI)
      db.py               <- SQLite storage (user profile, perceptions, relationships, user memories, memories, turns, etc.)
      freefall.py         <- Freefall whole-PC control runner
      overlay.py          <- native Windows breathing border + Drop cursor overlay
      whatsapp_worker.py  <- WhatsApp "PIXI" group background listener
      agent.py            <- model chain, task routing, Freefall task routing
      main.py             <- FastAPI server + API endpoints
      tools.py            -> PC control tool dispatch
      config.py           -> paths and settings (incl. WHATSAPP_NUMBER, FREEFALL_*)
      events.py           -> WebSocket broadcast hub
    freefall_runtime/     <- vendored Freefall v0.3.0 + Python venv (git-ignored)
    static/               <- frontend (no build step)
      favicon.png         <- PIXI favicon
      apple-touch-icon.png
      pixi_profile.png    <- PIXI logo / WhatsApp group profile image
    scripts/              <- helper scripts
    requirements.txt      <- Python dependencies
    run.cmd / run.ps1     <- Windows launcher (starts WhatsApp worker + server)
    .env.example          <- example environment settings
    data/                 <- local runtime data (git-ignored)
    .venv/                <- local virtual env (git-ignored)
```

---

## 10) Version

- **PIXI Version:** 4.0.1
- **Setup guide:** `README.md`

## Answer to the Meaning of Life

The meaning of life is 42.

## Answer to the Meaning of Life

The meaning of life is 42.

## Answer to the Meaning of Life

The meaning of life is 42.

## Answer to the Meaning of Life

The meaning of life is 42.
