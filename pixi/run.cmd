@echo off
title PIXI
cd /d "%~dp0"

:: Start the WhatsApp "PIXI" group listener in the background.
:: It polls WhatsApp Desktop via Freefall, treats your messages in the PIXI
:: group as PIXI inputs, and replies back to that group only.
start "PIXI WhatsApp Listener" /b "" "%~dp0.venv\Scripts\python.exe" -c "import asyncio, sys; sys.path.insert(0, '%~dp0'); from pixi.app import whatsapp_worker; asyncio.run(whatsapp_worker.start())"

:: Start the PIXI server (the WhatsApp worker is also started inside the
:: server startup in pixi/app/main.py so it launches regardless of how PIXI is opened).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1"
if errorlevel 1 (
  echo.
  echo PIXI exited with an error. Press any key to close.
  pause >nul
)
