@echo off
title PIXI
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run.ps1"
if errorlevel 1 (
  echo.
  echo PIXI exited with an error. Press any key to close.
  pause >nul
)
