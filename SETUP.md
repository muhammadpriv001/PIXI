# PIXI (Version 3.2.0) — Setup Guide

This guide explains how to set up and run **PIXI** on a Windows PC, even if you are not technical.  
If you are using an AI assistant to help you, you can give it this file and say: *"Follow SETUP.md to install and run PIXI on my Windows PC."*

---

## What is PIXI?

PIXI is a local AI desktop companion that runs on your Windows computer.

- It has a local web UI (opens in your browser).
- It can chat as different characters/personas.
- It can remember things, run tools, and help with PC tasks.
- It uses **OpenCode CLI** as the main AI brain (with model fallback).
- Your local PIXI data (database, uploads, voice/face data, screenshots, `.env`) stays on your machine and is git-ignored.

Project folder to run: `pixi/`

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
- starts the PIXI server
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
```

### OpenCode model settings (main AI brain)

PIXI uses OpenCode CLI and a model fallback chain. Defaults are already configured in code, but you can override with environment variables:

```env
# Preferred model (tried first)
OPENCODE_MODEL=opencode/deepseek-v4.1-flash-free

# Comma-separated fallback chain (tried in order)
OPENCODE_MODELS=opencode/deepseek-v4.1-flash-free,opencode/iceman-free,opencode/nemotron-3.5-super-vl-free,opencode/flint-v1.1-free,opencode/muse-ember-1.1-free,opencode/mimo-v2.6-flash-free,opencode/hy4-flash-free,opencode/subq-savant-1.4-free,opencode/nemotron-3.5-lightning-free,opencode/tidepool-alpha-free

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
- Use Settings to adjust options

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

---

## 9) Project layout (quick)

```text
PIXI/
  SETUP.md                <- this setup guide
  pixi/
    app/                  <- backend (FastAPI)
    static/               <- frontend (no build step)
    scripts/              <- helper scripts
    requirements.txt      <- Python dependencies
    run.cmd / run.ps1     <- Windows launcher
    .env.example          <- example environment settings
    data/                 <- local runtime data (git-ignored)
    .venv/                <- local virtual env (git-ignored)
```

---

## 10) Version

- **PIXI Version:** 3.2.0
- **Setup guide:** `SETUP.md`
