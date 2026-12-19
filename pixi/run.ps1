# PIXI launcher (PowerShell). Double-click run.cmd, or right-click this file -> Run with PowerShell.
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

$Port = if ($env:PIXI_PORT) { [int]$env:PIXI_PORT } else { 8765 }
$Url  = "http://127.0.0.1:$Port"
$Venv = Join-Path $PSScriptRoot ".venv"
$Py   = Join-Path $Venv "Scripts\python.exe"
$ElectronExe = Join-Path $PSScriptRoot "node_modules\electron\dist\electron.exe"
$ElectronCmd = Join-Path $PSScriptRoot "node_modules\.bin\electron.cmd"

function Start-PixiApp {
  if (Test-Path $ElectronExe) {
    Start-Process -FilePath $ElectronExe -ArgumentList @($PSScriptRoot) -WorkingDirectory $PSScriptRoot | Out-Null
    return $true
  }
  if (Test-Path $ElectronCmd) {
    Start-Process -FilePath $ElectronCmd -ArgumentList @(".") -WorkingDirectory $PSScriptRoot -WindowStyle Hidden | Out-Null
    return $true
  }
  Write-Host "  The PIXI desktop app is not installed yet." -ForegroundColor Red
  Write-Host "  Run 'npm install' in $PSScriptRoot once, then start PIXI again." -ForegroundColor Red
  return $false
}

function Find-Python {
  $candidates = @(
    (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"),
    (Join-Path $env:USERPROFILE ".local\bin\python3.12.exe"),
    (Join-Path $env:USERPROFILE ".local\bin\python3.11.exe")
  )
  foreach ($c in $candidates) { if (Test-Path $c) { return $c } }
  foreach ($name in @("python3.12", "python3.11", "python")) {
    $cmd = Get-Command $name -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source) { return $cmd.Source }
  }
  return $null
}

# Already running? Open the desktop app instead of failing on a busy port.
try {
  Invoke-WebRequest -UseBasicParsing "$Url/api/health" -TimeoutSec 2 | Out-Null
  Write-Host ""
  Write-Host "  PIXI is already running at $Url" -ForegroundColor Cyan
  Start-PixiApp | Out-Null
  exit 0
} catch {
  # Not running yet.
}

if (-not (Test-Path $Py)) {
  Write-Host ""
  Write-Host "  PIXI - first run setup" -ForegroundColor Cyan
  Write-Host "  ----------------------------------------"
  $base = Find-Python
  if (-not $base) {
    Write-Host "  Python 3.11/3.12 was not found." -ForegroundColor Red
    Write-Host "  Install it from https://www.python.org/downloads/ (tick 'Add to PATH'), then run this again."
    Read-Host "  Press Enter to close"
    exit 1
  }
  Write-Host "  Creating a private Python environment in .venv ..."
  & $base -m venv $Venv
  if (-not (Test-Path $Py)) {
    Write-Host "  Could not create the environment." -ForegroundColor Red
    Read-Host "  Press Enter to close"
    exit 1
  }
  Write-Host "  Installing dependencies (first run only, a few minutes) ..."
  & $Py -m pip install --upgrade pip
  & $Py -m pip install -r (Join-Path $PSScriptRoot "requirements.txt")
  if ($LASTEXITCODE -ne 0) {
    Write-Host "  Dependency install failed. See the messages above." -ForegroundColor Red
    Read-Host "  Press Enter to close"
    exit 1
  }
}

# The desktop frontend (Electron) is what the user sees; make sure it exists.
if (-not (Test-Path $ElectronExe) -and -not (Test-Path $ElectronCmd)) {
  if (Get-Command npm -ErrorAction SilentlyContinue) {
    Write-Host ""
    Write-Host "  Installing desktop dependencies (Electron, first run only) ..." -ForegroundColor Cyan
    & npm install --no-audit --no-fund --prefix $PSScriptRoot
    # npm may skip Electron's binary download in restricted setups; run it
    # explicitly so the app can open.
    $electronInstall = Join-Path $PSScriptRoot "node_modules\electron\install.js"
    if (-not (Test-Path $ElectronExe) -and (Test-Path $electronInstall)) {
      & node $electronInstall
    }
  }
  if (-not (Test-Path $ElectronExe) -and -not (Test-Path $ElectronCmd)) {
    Write-Host "  Node.js/npm was not found or Electron could not be installed." -ForegroundColor Red
    Write-Host "  Install Node.js from https://nodejs.org/ then run this again." -ForegroundColor Red
    Read-Host "  Press Enter to close"
    exit 1
  }
}

# First boot: trigger Google auto-setup helper once (separate window, waits for PIXI server).
$googleMarker = Join-Path $PSScriptRoot "data\.google_setup_prompted"
$googleHelper = Join-Path $PSScriptRoot "scripts\google_auto_setup.py"
if ((Test-Path $googleHelper) -and -not (Test-Path $googleMarker)) {
  try { New-Item -ItemType Directory -Force -Path (Join-Path $PSScriptRoot "data") | Out-Null } catch {}
  try { Set-Content -LiteralPath $googleMarker -Value (Get-Date).ToString("s") -Encoding UTF8 } catch {}
  Write-Host ""
  Write-Host "  Launching guided Google setup helper (first boot) ..." -ForegroundColor Cyan
  Start-Process powershell -ArgumentList @(
    "-NoProfile", "-ExecutionPolicy", "Bypass", "-NoExit", "-Command",
    "Set-Location -LiteralPath '$PSScriptRoot'; for (`$i=0; `$i -lt 60; `$i++) { try { Invoke-WebRequest -UseBasicParsing '$Url/api/health' -TimeoutSec 1 | Out-Null; break } catch { Start-Sleep -Milliseconds 800 } }; & '$Py' 'scripts\google_auto_setup.py'"
  ) | Out-Null
}

Write-Host ""
Write-Host "  PIXI is starting in its desktop window ..." -ForegroundColor Cyan
Write-Host "  Local address: $Url"
Write-Host ""

# The Electron desktop shell owns the app: it starts the backend if needed and
# stops it again when the PIXI window is closed.  No system browser is used.
$env:PIXI_SERVER_START_GRACE = "0"
if (-not (Start-PixiApp)) { Read-Host "  Press Enter to close"; exit 1 }
exit 0
