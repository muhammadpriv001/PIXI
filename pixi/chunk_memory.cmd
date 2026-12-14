@echo off
title PIXI memory compression
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0chunk_memory.ps1" %*
if errorlevel 1 pause >nul
