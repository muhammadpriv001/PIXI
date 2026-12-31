# PIXI launcher (PowerShell). Double-click run.cmd, or right-click this file -> Run with PowerShell.
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

$Port = if ($env:PIXI_PORT) { [int]$env:PIXI_PORT } else { 8765 }
$WaPort = if ($env:WHATSAPP_WS_PORT) { [int]$env:WHATSAPP_WS_PORT } else { 8766 }
$Url  = "http://127.0.0.1:$Port"
$Venv = Join-Path $PSScriptRoot ".venv"
$Py   = Join-Path $Venv "Scripts\python.exe"
$ElectronExe = Join-Path $PSScriptRoot "node_modules\electron\dist\electron.exe"
$ElectronCmd = Join-Path $PSScriptRoot "node_modules\.bin\electron.cmd"
$DataDir = Join-Path $PSScriptRoot "data"
$LogDir  = Join-Path $DataDir "logs"
$ServerOutLog = Join-Path $LogDir "pixi_server.out.log"
$ServerErrLog = Join-Path $LogDir "pixi_server.err.log"

function Start-PixiApp {
  if (Test-Path $ElectronExe) {
    Start-Process -FilePath $ElectronExe -ArgumentList @(".") -WorkingDirectory $PSScriptRoot | Out-Null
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

function Test-PixiHealth {
  try {
    $res = Invoke-WebRequest -UseBasicParsing "$Url/api/health" -TimeoutSec 2
    if ($res.StatusCode -ne 200) { return $false }
    $json = $res.Content | ConvertFrom-Json
    return ($json -and $json.app -eq "PIXI")
  } catch {
    return $false
  }
}

function Get-PixiPortListeners {
  $found = @()
  try {
    $found = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
      Where-Object { $_.LocalPort -eq $Port -or $_.LocalPort -eq $WaPort })
  } catch {
    $found = @()
  }
  return $found
}

function Stop-PreviousPixi {
  $targets = New-Object System.Collections.Generic.HashSet[int]

  # Kill our own Electron shell (its single-instance lock would otherwise keep
  # the old window/backend alive), any uvicorn backend for PIXI, and any
  # leftover Node.js WhatsApp bridge.
  try {
    $procs = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)
  } catch {
    $procs = @()
  }
  foreach ($p in $procs) {
    try {
      $procId = [int]$p.ProcessId
      if ($procId -le 4 -or $procId -eq $PID) { continue }
      $name = [string]$p.Name
      $cmd  = [string]$p.CommandLine
      $exe  = [string]$p.ExecutablePath
      $match = $false
      if ($name -ieq "node.exe" -and $cmd -like "*whatsapp_bridge.js*") {
        $match = $true
      }
      if (($name -ieq "python.exe" -or $name -ieq "pythonw.exe") -and (
            $cmd -like "*app.main:app*" -or
            $cmd -like "*computer_controller.run_server*" -or
            $cmd -like "*terminal_controller*run_server.py*" -or
            $cmd -like "*browser_controller*launcher.py*"
          )) {
        $match = $true
      }
      if ($name -ieq "electron.exe") {
        if ($ElectronExe -and $exe -and ($exe -ieq $ElectronExe)) {
          $match = $true
        } elseif ($cmd -and $cmd.IndexOf($PSScriptRoot, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) {
          $match = $true
        }
      }
      if ($match) { [void]$targets.Add($procId) }
    } catch {
      # Ignore processes we cannot inspect.
    }
  }

  # Also take over whatever is listening on the PIXI / WhatsApp WebSocket ports.
  foreach ($l in @(Get-PixiPortListeners)) {
    try {
      $lid = [int]$l.OwningProcess
      if ($lid -gt 4 -and $lid -ne $PID) { [void]$targets.Add($lid) }
    } catch {}
  }

  # Also kill the PID recorded in whatsapp_bridge.lock (covers cases where
  # Get-CimInstance is restricted or misses the Node bridge process).
  $waLockPath = Join-Path $DataDir "whatsapp_bridge.lock"
  if (Test-Path -LiteralPath $waLockPath) {
    try {
      $lockPid = [int]((Get-Content -LiteralPath $waLockPath -Raw -ErrorAction SilentlyContinue).Trim())
      if ($lockPid -gt 4 -and $lockPid -ne $PID) { [void]$targets.Add($lockPid) }
    } catch {}
  }

  if ($targets.Count -eq 0) { return }

  Write-Host "  Stopping previous PIXI server/bridge/app instance ..." -ForegroundColor Yellow
  foreach ($procId in @($targets)) {
    try { & taskkill /PID $procId /T /F 2>$null | Out-Null } catch {}
  }

  # Wait for the ports to be released so the new backend can bind cleanly.
  for ($i = 0; $i -lt 16; $i++) {
    Start-Sleep -Milliseconds 500
    $listeners = @(Get-PixiPortListeners)
    if ($listeners.Count -eq 0) { break }
    if ($i -eq 7) {
      foreach ($l in $listeners) {
        try {
          $lid = [int]$l.OwningProcess
          if ($lid -gt 4 -and $lid -ne $PID) {
            & taskkill /PID $lid /T /F 2>$null | Out-Null
          }
        } catch {}
      }
    }
  }

  Remove-Item -LiteralPath (Join-Path $DataDir "whatsapp_bridge.lock") -Force -ErrorAction SilentlyContinue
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

# The desktop frontend (Electron) and WhatsApp bridge deps are required; make sure they exist.
$WaDepDir = Join-Path $PSScriptRoot "node_modules\whatsapp-web.js"
if ((-not (Test-Path $ElectronExe) -and -not (Test-Path $ElectronCmd)) -or (-not (Test-Path $WaDepDir))) {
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

# Ensure an invisible second monitor (Virtual Display Driver) is installed and
# extended so NOCA automates Monitor 2 while PIXI stays untouched on Monitor 1.
if ($env:PIXI_SKIP_VDD_INSTALL -ne "1") {
  try {
    Add-Type -AssemblyName System.Windows.Forms -ErrorAction SilentlyContinue
    $screenCount = [System.Windows.Forms.Screen]::AllScreens.Count
    $vddInstaller = Join-Path $PSScriptRoot "scripts\install_virtual_display.ps1"
    if (($screenCount -lt 2) -and (Test-Path -LiteralPath $vddInstaller)) {
      Write-Host ""
      Write-Host "  Only 1 display detected - installing virtual second monitor for NOCA ..." -ForegroundColor Cyan
      & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $vddInstaller
      if ($LASTEXITCODE -ne 0) {
        Write-Host "  Virtual second monitor setup did not finish (exit $LASTEXITCODE); continuing with current display." -ForegroundColor Yellow
      }
    }
  } catch {
    Write-Host "  Virtual second monitor check skipped: $($_.Exception.Message)" -ForegroundColor Yellow
  }
}

# Ensure NVIDIA NOCA runtime (agent + Windows controllers + localhost TLS) is
# installed automatically on first run so the user never has to run setup manually.
if ($env:PIXI_SKIP_NOCA_INSTALL -ne "1") {
  $nocaAgentBin = Join-Path $PSScriptRoot "noca_runtime\agent_venv\Scripts\noca-agent.exe"
  $nocaCtrlPy   = Join-Path $PSScriptRoot "noca_runtime\controllers_venv\Scripts\python.exe"
  $nocaSetup    = Join-Path $PSScriptRoot "scripts\setup_noca.ps1"
  if ((-not (Test-Path -LiteralPath $nocaAgentBin) -or -not (Test-Path -LiteralPath $nocaCtrlPy)) -and (Test-Path -LiteralPath $nocaSetup)) {
    Write-Host ""
    Write-Host "  Installing NVIDIA NOCA automation runtime (first run only, a few minutes) ..." -ForegroundColor Cyan
    try {
      & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $nocaSetup
      if ($LASTEXITCODE -ne 0) {
        Write-Host "  NVIDIA NOCA setup did not finish (exit $LASTEXITCODE); PIXI will still start." -ForegroundColor Yellow
      }
    } catch {
      Write-Host "  NVIDIA NOCA setup failed: $($_.Exception.Message); PIXI will still start." -ForegroundColor Yellow
    }
  }
}


# Ensure Docker Desktop is installed (first run) so the Decepticon red-team
# sandbox can run locally. Requires winget; admin/UAC prompt may appear.
if ($env:PIXI_SKIP_DOCKER_INSTALL -ne "1") {
  $dockerCmd = Get-Command docker -ErrorAction SilentlyContinue
  $dockerDesktopExe = Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"
  if (-not $dockerCmd -and -not (Test-Path -LiteralPath $dockerDesktopExe)) {
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget) {
      Write-Host ""
      Write-Host "  Installing Docker Desktop (first run only, required for Decepticon) ..." -ForegroundColor Cyan
      try {
        & winget install -e --id Docker.DockerDesktop --accept-package-agreements --accept-source-agreements -h
        if ($LASTEXITCODE -ne 0) {
          Write-Host "  Docker Desktop install did not finish (exit $LASTEXITCODE). Install it manually from https://www.docker.com/products/docker-desktop/" -ForegroundColor Yellow
        } else {
          Write-Host "  Docker Desktop installed. A reboot/logoff may be required before the engine is ready." -ForegroundColor Yellow
        }
      } catch {
        Write-Host "  Docker Desktop install failed: $($_.Exception.Message)" -ForegroundColor Yellow
      }
      # Refresh PATH for this process so docker.exe is visible after install.
      $env:Path = [System.Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [System.Environment]::GetEnvironmentVariable('Path','User')
    } else {
      Write-Host "  winget not found; install Docker Desktop manually from https://www.docker.com/products/docker-desktop/" -ForegroundColor Yellow
    }
  }
}

# Ensure Docker is running (required for the Decepticon isolated red-team runtime).
# Starts Docker Desktop / waits for the engine; installs on first run above when possible.
# If the Decepticon compose file has been prepared, it also brings that stack up
# (can be disabled with PIXI_DECEPTICON_AUTOSTART=0).
function Start-DockerForPixi {
  if ($env:PIXI_SKIP_DOCKER -eq "1") { return }
  # Refresh PATH (Docker Desktop install may not have updated this session).
  $env:Path = [System.Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [System.Environment]::GetEnvironmentVariable('Path','User')
  $dockerBin = Join-Path $env:ProgramFiles "Docker\Docker\resources\bin"
  if ((Test-Path -LiteralPath $dockerBin) -and ($env:Path -notlike "*$dockerBin*")) { $env:Path = "$dockerBin;$env:Path" }
  $dockerCmd = Get-Command docker -ErrorAction SilentlyContinue
  $dockerExe = $null
  if ($dockerCmd -and $dockerCmd.Source) { $dockerExe = $dockerCmd.Source }
  elseif (Test-Path -LiteralPath (Join-Path $dockerBin "docker.exe")) { $dockerExe = Join-Path $dockerBin "docker.exe" }
  $dockerDesktop = Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"
  if (-not $dockerExe -and -not (Test-Path -LiteralPath $dockerDesktop)) {
    Write-Host "  Docker not found (Decepticon red-team sandbox needs Docker Desktop). Skipping." -ForegroundColor DarkYellow
    return
  }
  if (-not $dockerExe) { $dockerExe = "docker" }

  $dockerReady = $false
  try {
    & $dockerExe info --format '{{.ServerVersion}}' 1>$null 2>$null
    if ($LASTEXITCODE -eq 0) { $dockerReady = $true }
  } catch { $dockerReady = $false }

  if (-not $dockerReady) {
    if (Test-Path -LiteralPath $dockerDesktop) {
      Write-Host "  Starting Docker Desktop (required for Decepticon) ..." -ForegroundColor Cyan
      try { Start-Process -FilePath $dockerDesktop | Out-Null } catch {}
    } else {
      Write-Host "  Docker engine is not running. Start Docker Desktop to enable Decepticon." -ForegroundColor Yellow
    }
    $deadline = (Get-Date).AddSeconds(120)
    while ((Get-Date) -lt $deadline) {
      Start-Sleep -Seconds 3
      try {
        & $dockerExe info --format '{{.ServerVersion}}' 1>$null 2>$null
        if ($LASTEXITCODE -eq 0) { $dockerReady = $true; break }
      } catch {}
    }
  }

  if (-not $dockerReady) {
    Write-Host "  Docker engine is not ready yet; PIXI will still start (Decepticon will wait for Docker)." -ForegroundColor Yellow
    return
  }
  Write-Host "  Docker engine is ready." -ForegroundColor Green

  # Auto-start the Decepticon stack (prepares clone/env/compose on first run,
  # waits for the OpenShell gateway and restarts langgraph if it raced it).
  if ($env:PIXI_DECEPTICON_AUTOSTART -eq "0") { return }
  Write-Host "  Starting Decepticon isolated runtime (first run prepares it) ..." -ForegroundColor Cyan
  try {
    Push-Location -LiteralPath $PSScriptRoot
    & $Py -c "import sys; from app.decepticon import runtime; r = runtime.up(progress=lambda m: print('    ' + m, flush=True)); sys.exit(0 if r.get('ok') else 1)"
    $dcCode = $LASTEXITCODE
    Pop-Location
    if ($dcCode -eq 0) {
      Write-Host "  Decepticon runtime is up." -ForegroundColor Green
    } else {
      Write-Host "  Decepticon runtime did not start automatically; PIXI can start it on demand." -ForegroundColor Yellow
    }
  } catch {
    try { Pop-Location } catch {}
    Write-Host "  Decepticon runtime auto-start skipped: $($_.Exception.Message)" -ForegroundColor Yellow
  }
}

Start-DockerForPixi

# Always restart cleanly: stop any old server, WhatsApp bridge or Electron app.
Stop-PreviousPixi

try { New-Item -ItemType Directory -Force -Path $LogDir | Out-Null } catch {}

# First boot: trigger Google auto-setup helper once (separate window, waits for PIXI server).
$googleMarker = Join-Path $DataDir ".google_setup_prompted"
$googleHelper = Join-Path $PSScriptRoot "scripts\google_auto_setup.py"
if ((Test-Path $googleHelper) -and -not (Test-Path $googleMarker)) {
  try { Set-Content -LiteralPath $googleMarker -Value (Get-Date).ToString("s") -Encoding UTF8 } catch {}
  Write-Host ""
  Write-Host "  Launching guided Google setup helper (first boot) ..." -ForegroundColor Cyan
  Start-Process powershell -ArgumentList @(
    "-NoProfile", "-ExecutionPolicy", "Bypass", "-NoExit", "-Command",
    "Set-Location -LiteralPath '$PSScriptRoot'; for (`$i=0; `$i -lt 60; `$i++) { try { Invoke-WebRequest -UseBasicParsing '$Url/api/health' -TimeoutSec 1 | Out-Null; break } catch { Start-Sleep -Milliseconds 800 } }; & '$Py' 'scripts\google_auto_setup.py'"
  ) | Out-Null
}

# Auto-wake the Google Colab Pro Unified Gateway (VLM + PersonaPlex) if it idled out.
# Probes GET <health_url> (3s timeout); if HTTP 200 it continues immediately, otherwise
# opens the saved Colab notebook URL and triggers Ctrl+F9 (Run All) automatically.
if ($env:PIXI_SKIP_COLAB_WAKE -ne "1") {
  $colabState = Join-Path $DataDir "colab_state.json"
  $colabWake  = Join-Path $PSScriptRoot "scripts\colab_auto_restart.py"
  if ((Test-Path -LiteralPath $colabState) -and (Test-Path -LiteralPath $colabWake)) {
    Write-Host "  Checking self-hosted Colab GPU gateway ..." -ForegroundColor Cyan
    try {
      & $Py $colabWake
    } catch {
      Write-Host "  Colab auto-wake skipped: $($_.Exception.Message)" -ForegroundColor Yellow
    }
  }
}

Write-Host ""
Write-Host "  PIXI is starting ..." -ForegroundColor Cyan
Write-Host "  Local address: $Url"
Write-Host "  Starting backend server (this also starts the WhatsApp WebSocket server and Node.js bridge) ..."

# Start the FastAPI backend ourselves so a startup failure is reported here.
# Its startup hook launches the WhatsApp WebSocket server and the Node bridge.
$env:PIXI_PORT = "$Port"
$serverProc = $null
try {
  $serverProc = Start-Process -FilePath $Py `
    -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "$Port") `
    -WorkingDirectory $PSScriptRoot `
    -WindowStyle Hidden `
    -RedirectStandardOutput $ServerOutLog `
    -RedirectStandardError $ServerErrLog `
    -PassThru
} catch {
  Write-Host "  Could not launch the PIXI server: $($_.Exception.Message)" -ForegroundColor Red
  Read-Host "  Press Enter to close"
  exit 1
}

$deadline = (Get-Date).AddSeconds(90)
$serverReady = $false
while ((Get-Date) -lt $deadline) {
  if (Test-PixiHealth) { $serverReady = $true; break }
  if ($serverProc.HasExited) { break }
  Start-Sleep -Milliseconds 500
}

if (-not $serverReady) {
  Write-Host "  PIXI server did not start." -ForegroundColor Red
  if (Test-Path $ServerErrLog) {
    Write-Host "  Last server log lines:" -ForegroundColor DarkYellow
    Get-Content -LiteralPath $ServerErrLog -Tail 30 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host "    $_" }
  }
  try {
    if ($serverProc -and -not $serverProc.HasExited) {
      & taskkill /PID $serverProc.Id /T /F 2>$null | Out-Null
    }
  } catch {}
  Read-Host "  Press Enter to close"
  exit 1
}

Write-Host "  Backend server is ready." -ForegroundColor Green
Write-Host "  Opening the PIXI desktop window ..."

# The Electron desktop shell reuses the backend we just started and stops it
# again when the PIXI window is closed (PIXI_SERVER_PID).
$env:PIXI_SERVER_START_GRACE = "5"
$env:PIXI_SERVER_PID = [string]$serverProc.Id
if (-not (Start-PixiApp)) {
  try { & taskkill /PID $serverProc.Id /T /F 2>$null | Out-Null } catch {}
  Read-Host "  Press Enter to close"
  exit 1
}
exit 0
