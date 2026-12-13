# Compress old conversation turns into durable memories, then delete the raw turns.
# Usage: double-click chunk_memory.cmd, or:
#   powershell -ExecutionPolicy Bypass -File chunk_memory.ps1 -Keep 40
param([int]$Keep = 40)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

$Py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) {
  Write-Host "PIXI is not set up yet. Run run.cmd once first." -ForegroundColor Red
  Read-Host "Press Enter to close"
  exit 1
}

Write-Host ""
Write-Host "  PIXI memory compression" -ForegroundColor Cyan
Write-Host "  Keeping the last $Keep turns verbatim; everything older is distilled." -ForegroundColor DarkGray
Write-Host ""

& $Py -c "import asyncio; from app.db import init; from app.memory import chunk; init(); print(asyncio.run(chunk(None, $Keep, True)))"

Write-Host ""
Read-Host "Done. Press Enter to close"
