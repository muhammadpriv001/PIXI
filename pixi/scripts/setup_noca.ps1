<#
.SYNOPSIS
  Install and configure NVIDIA NOCA (agent + Windows controllers) for PIXI,
  generate localhost TLS credentials, and verify the virtual second display.

.DESCRIPTION
  1. Clones (or updates) https://github.com/NVIDIA/NOCA.git into pixi/noca_runtime/NOCA.
  2. Creates isolated Python 3.12 virtual environments via uv (preferred) or python:
     - pixi/noca_runtime/agent_venv        (installs NOCA/agent -> noca-agent)
     - pixi/noca_runtime/controllers_venv  (installs NOCA/controllers requirements)
  3. Generates localhost TLS certificates (ca.pem, server-cert.pem, server-key.pem)
     and a random bearer token (service-auth-token) under pixi/data/noca_tls/.
  4. Checks whether a second monitor (e.g. Virtual Display Driver) is attached and
     prints one-step instructions if only 1 monitor is present.
#>
[CmdletBinding()]
param(
  [switch]$SkipControllers,
  [switch]$InstallBrowserController,
  [switch]$UpdateRepo
)

$ErrorActionPreference = 'Continue'

$PixiRoot = Split-Path -Parent $PSScriptRoot
$RuntimeDir = Join-Path $PixiRoot 'noca_runtime'
$RepoDir = Join-Path $RuntimeDir 'NOCA'
$AgentVenv = Join-Path $RuntimeDir 'agent_venv'
$CtrlVenv = Join-Path $RuntimeDir 'controllers_venv'
$TlsDir = Join-Path $PixiRoot 'data\noca_tls'

New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null
New-Item -ItemType Directory -Force -Path $TlsDir | Out-Null

Write-Host "=== PIXI -> NVIDIA NOCA Setup ===" -ForegroundColor Cyan

# 1. Check uv / python / git
$git = Get-Command git -ErrorAction SilentlyContinue
if (-not $git) { throw "git is required on PATH." }
$uv = Get-Command uv -ErrorAction SilentlyContinue

# 2. Clone or update NVIDIA/NOCA
if (-not (Test-Path (Join-Path $RepoDir '.git'))) {
  Write-Host "[1/4] Cloning NVIDIA/NOCA into $RepoDir ..." -ForegroundColor Yellow
  & git clone --depth 1 https://github.com/NVIDIA/NOCA.git $RepoDir
  if ($LASTEXITCODE -ne 0) { throw "git clone failed with exit code $LASTEXITCODE" }
} elseif ($UpdateRepo) {
  Write-Host "[1/4] Updating NVIDIA/NOCA repository ..." -ForegroundColor Yellow
  Push-Location $RepoDir
  try {
    & git pull --ff-only
  } finally {
    Pop-Location
  }
} else {
  Write-Host "[1/4] NOCA repository already present at $RepoDir" -ForegroundColor Green
}

# 3. Install noca-agent into agent_venv (Python 3.12+)
Write-Host "[2/4] Setting up NOCA agent environment ($AgentVenv) ..." -ForegroundColor Yellow
$AgentDir = Join-Path $RepoDir 'agent'
if ($uv) {
  if (-not (Test-Path (Join-Path $AgentVenv 'Scripts\python.exe'))) {
    & uv venv --python 3.12 $AgentVenv
    if ($LASTEXITCODE -ne 0) { throw "uv venv for agent failed." }
  }
  & uv pip install --python (Join-Path $AgentVenv 'Scripts\python.exe') -e $AgentDir
  if ($LASTEXITCODE -ne 0) { throw "uv pip install for noca-agent failed." }
} else {
  if (-not (Test-Path (Join-Path $AgentVenv 'Scripts\python.exe'))) {
    & python -m venv $AgentVenv
    if ($LASTEXITCODE -ne 0) { throw "python -m venv for agent failed." }
  }
  & (Join-Path $AgentVenv 'Scripts\python.exe') -m pip install --upgrade pip
  & (Join-Path $AgentVenv 'Scripts\python.exe') -m pip install -e $AgentDir
  if ($LASTEXITCODE -ne 0) { throw "pip install for noca-agent failed." }
}

# 4. Install NOCA Windows controllers into controllers_venv
if (-not $SkipControllers) {
  Write-Host "[3/4] Setting up NOCA controllers environment ($CtrlVenv) ..." -ForegroundColor Yellow
  $CtrlDir = Join-Path $RepoDir 'controllers'
  $ReqFile = if ($InstallBrowserController) {
    Join-Path $CtrlDir 'requirements.txt'
  } else {
    Join-Path $CtrlDir 'computer_controller\requirements.txt'
  }
  if ($uv) {
    if (-not (Test-Path (Join-Path $CtrlVenv 'Scripts\python.exe'))) {
      & uv venv --python 3.12 $CtrlVenv
      if ($LASTEXITCODE -ne 0) { throw "uv venv for controllers failed." }
    }
    & uv pip install --python (Join-Path $CtrlVenv 'Scripts\python.exe') -r $ReqFile
    if ($LASTEXITCODE -ne 0) { throw "uv pip install for controllers failed." }
    # Terminal controller shares FastAPI/Uvicorn/Pydantic already installed; ensure psutil/httpx/websockets are present.
    & uv pip install --python (Join-Path $CtrlVenv 'Scripts\python.exe') psutil httpx websockets
  } else {
    if (-not (Test-Path (Join-Path $CtrlVenv 'Scripts\python.exe'))) {
      & python -m venv $CtrlVenv
      if ($LASTEXITCODE -ne 0) { throw "python -m venv for controllers failed." }
    }
    & (Join-Path $CtrlVenv 'Scripts\python.exe') -m pip install --upgrade pip
    & (Join-Path $CtrlVenv 'Scripts\python.exe') -m pip install -r $ReqFile psutil httpx websockets
    if ($LASTEXITCODE -ne 0) { throw "pip install for controllers failed." }
  }
}

# 5. Generate localhost TLS credentials & bearer token via agent_venv's cryptography
Write-Host "[4/4] Generating localhost TLS certificates & service token in $TlsDir ..." -ForegroundColor Yellow
$AgentPy = Join-Path $AgentVenv 'Scripts\python.exe'
$CertScript = @"
import datetime, ipaddress, secrets
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

tls_dir = Path(r'$TlsDir')
tls_dir.mkdir(parents=True, exist_ok=True)
ca_path = tls_dir / 'ca.pem'
cert_path = tls_dir / 'server-cert.pem'
key_path = tls_dir / 'server-key.pem'
tok_path = tls_dir / 'service-auth-token'

if not tok_path.exists():
    tok_path.write_text(secrets.token_urlsafe(32), encoding='utf-8')

if not (ca_path.exists() and cert_path.exists() and key_path.exists()):
    now = datetime.datetime.now(datetime.timezone.utc)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'PIXI NOCA Local CA')])
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    srv_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    srv_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'localhost')])
    san = x509.SubjectAlternativeName([
        x509.DNSName('localhost'),
        x509.IPAddress(ipaddress.ip_address('127.0.0.1')),
        x509.IPAddress(ipaddress.ip_address('::1')),
    ])
    srv_cert = (
        x509.CertificateBuilder()
        .subject_name(srv_name)
        .issuer_name(ca_name)
        .public_key(srv_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(san, critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    ca_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    cert_path.write_bytes(srv_cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        srv_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
print('TLS credentials ready:', tls_dir)
"@
& $AgentPy -c $CertScript
if ($LASTEXITCODE -ne 0) { throw "Failed to generate NOCA TLS credentials." }

# 6. Check display configuration (invisible second monitor)
Add-Type -AssemblyName System.Windows.Forms
$screens = [System.Windows.Forms.Screen]::AllScreens
Write-Host ""
Write-Host "Detected displays ($($screens.Count)):" -ForegroundColor Cyan
foreach ($s in $screens) {
  $role = if ($s.Primary) { "Primary (PIXI Electron)" } else { "Secondary (NOCA Automation Desktop)" }
  Write-Host ("  - {0}: {1}x{2} at ({3},{4}) [{5}]" -f $s.DeviceName, $s.Bounds.Width, $s.Bounds.Height, $s.Bounds.X, $s.Bounds.Y, $role)
}

if ($screens.Count -lt 2) {
  Write-Host ""
  Write-Host "NOTE: Only 1 display is currently active." -ForegroundColor Yellow
  Write-Host "To give NOCA an invisible second screen while PIXI stays untouched on Screen 1:" -ForegroundColor Yellow
  Write-Host "  1. Install the free Virtual Display Driver (VDD):" -ForegroundColor White
  Write-Host "     https://github.com/VirtualDrivers/Virtual-Display-Driver/releases" -ForegroundColor Cyan
  Write-Host "     (or via winget: winget install VirtualDrivers.Virtual-Display-Driver)" -ForegroundColor Cyan
  Write-Host "  2. In Windows Display Settings, set Multiple Displays -> 'Extend these displays'." -ForegroundColor White
  Write-Host "  3. Keep your physical monitor as Main Display (Monitor 1) and the virtual display as Monitor 2." -ForegroundColor White
} else {
  Write-Host ""
  Write-Host "Second display detected! PIXI will stay on Monitor 1 and NOCA will automate Monitor 2." -ForegroundColor Green
}

Write-Host ""
Write-Host "Next step: add your OpenAI-compatible NOCA model settings in pixi\.env:" -ForegroundColor Cyan
Write-Host "  NOCA_API_BASE_URL=https://api.openai.com/v1"
Write-Host "  NOCA_API_KEY=<your-api-key>"
Write-Host "  NOCA_MODEL=gpt-4.1"
Write-Host "Done!" -ForegroundColor Green
