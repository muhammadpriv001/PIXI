@echo off
setlocal
title PIXI
cd /d "%~dp0"

:: run.ps1 stops any previous PIXI server/bridge/Electron instance, starts the
:: FastAPI server (which also starts the WhatsApp WebSocket server and the
:: Node.js WhatsApp bridge), then opens the Electron desktop window.
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1"
if errorlevel 1 (
  echo.
  echo PIXI exited with an error. Press any key to close.
  pause >nul
)
endlocal
