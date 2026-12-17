@echo off
title PIXI
cd /d "%~dp0"

:: Start the Node.js WhatsApp WebSocket bridge in the background.
:: It connects to WhatsApp Web, relays messages from the PIXI group to PIXI
:: over WebSocket, and sends PIXI's replies back to WhatsApp.
:: No screenshots are used.
start "PIXI WhatsApp Bridge" /b "" node "%~dp0app\whatsapp_bridge.js"

:: Start the PIXI server (the WhatsApp WS server is also started inside the
:: server startup in pixi/app/main.py so it launches regardless of how PIXI is opened).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1"
if errorlevel 1 (
  echo.
  echo PIXI exited with an error. Press any key to close.
  pause >nul
)
