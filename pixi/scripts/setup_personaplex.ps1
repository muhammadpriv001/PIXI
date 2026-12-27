<#
.SYNOPSIS
  Optional installer for the full NVIDIA PersonaPlex 7B full-duplex speech server.
.DESCRIPTION
  By default PIXI runs PersonaPlex in ultra-light local mode (zero 15GB weights,
  zero NVIDIA GPU needed). Run this script ONLY if you have an NVIDIA GPU
  (16GB+ VRAM, or CPU-offload with 24GB+ RAM) and a Hugging Face token with
  access to https://huggingface.co/nvidia/personaplex-7b-v1.
#>
param(
  [switch]$CpuOffload,
  [switch]$StartServer
)

$ErrorActionPreference = 'Stop'
$PixiDir = Split-Path -Parent $PSScriptRoot
$RuntimeDir = Join-Path $PixiDir 'personaplex_runtime'
$RepoDir = Join-Path $RuntimeDir 'personaplex'
$VenvDir = Join-Path $RuntimeDir '.venv'
$VenvPy = Join-Path $VenvDir 'Scripts\python.exe'
$SslDir = Join-Path $PixiDir 'data\personaplex_ssl'

New-Item -ItemType Directory -Force -Path $RuntimeDir | Out-Null
New-Item -ItemType Directory -Force -Path $SslDir | Out-Null

if (-not (Test-Path (Join-Path $RepoDir 'moshi'))) {
  Write-Host '[PersonaPlex] Cloning https://github.com/NVIDIA/personaplex.git ...' -ForegroundColor Cyan
  git clone --depth 1 https://github.com/NVIDIA/personaplex.git $RepoDir
} else {
  Write-Host '[PersonaPlex] Repository already cloned.' -ForegroundColor Green
}

if (-not (Test-Path $VenvPy)) {
  Write-Host '[PersonaPlex] Creating isolated Python virtualenv...' -ForegroundColor Cyan
  if (Get-Command uv -ErrorAction SilentlyContinue) {
    uv venv --python 3.12 $VenvDir
  } else {
    python -m venv $VenvDir
  }
}

Write-Host '[PersonaPlex] Installing moshi package from NVIDIA/personaplex...' -ForegroundColor Cyan
if (Get-Command uv -ErrorAction SilentlyContinue) {
  uv pip install --python $VenvPy (Join-Path $RepoDir 'moshi')
  if ($CpuOffload) { uv pip install --python $VenvPy accelerate }
} else {
  & $VenvPy -m pip install --upgrade pip
  & $VenvPy -m pip install (Join-Path $RepoDir 'moshi')
  if ($CpuOffload) { & $VenvPy -m pip install accelerate }
}

Write-Host '[PersonaPlex] Setup complete.' -ForegroundColor Green
Write-Host 'Set HF_TOKEN in pixi/.env (after accepting https://huggingface.co/nvidia/personaplex-7b-v1)' -ForegroundColor Yellow

if ($StartServer) {
  $argsList = @('-m', 'moshi.server', '--ssl', $SslDir, '--port', '8998')
  if ($CpuOffload) { $argsList += '--cpu-offload' }
  Write-Host "[PersonaPlex] Launching moshi.server on port 8998..." -ForegroundColor Cyan
  & $VenvPy @argsList
}
