@echo off
title PIXI
cd /d "%~dp0"

:: Start the PIXI server. The WhatsApp WebSocket server and the Node.js
:: WhatsApp bridge are launched automatically by app/main.py on startup, so
:: there is no separate bridge window/process to start by hand.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1"
if errorlevel 1 (
  echo.
  echo PIXI exited with an error. Press any key to close.
  pause >nul
)
