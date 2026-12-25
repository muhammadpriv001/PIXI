<#
.SYNOPSIS
  Automatically installs and enables an invisible second monitor using the
  signed Virtual Display Driver (VirtualDrivers/Virtual-Display-Driver) and
  switches Windows to Extended display mode.

.DESCRIPTION
  Designed to be called automatically from pixi/run.ps1 so non-technical users
  never have to install a virtual monitor manually.
  - If 2+ displays are already active, exits immediately with code 0.
  - If the driver is already installed but displays are not extended, runs
    DisplaySwitch.exe /extend.
  - Otherwise downloads the latest signed Virtual Display Driver zip, requests
    one UAC elevation prompt, installs the Root\MttVDD display adapter via
    Windows SetupAPI + newdev.dll, and extends displays.
#>
[CmdletBinding()]
param(
  [switch]$Elevated,
  [string]$DriverDir = ""
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms

function Get-ScreenCount {
  try {
    return [System.Windows.Forms.Screen]::AllScreens.Count
  } catch {
    return 1
  }
}

function Test-IsAdmin {
  $id = [Security.Principal.WindowsIdentity]::GetCurrent()
  $p = New-Object Security.Principal.WindowsPrincipal($id)
  return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

if (-not $DriverDir) {
  $PixiRoot = Split-Path -Parent $PSScriptRoot
  $DriverDir = Join-Path $PixiRoot 'noca_runtime\vdd'
}

if ((Get-ScreenCount) -ge 2) {
  Write-Host "  Second display is already active ($(Get-ScreenCount) displays)." -ForegroundColor Green
  exit 0
}

function Enable-ExtendedDisplay {
  try {
    if (-not ('PixiDisplayTopology' -as [type])) {
      Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class PixiDisplayTopology {
  [DllImport("user32.dll")]
  public static extern int SetDisplayConfig(uint numPathArrayElements, IntPtr pathArray, uint numModeInfoArrayElements, IntPtr modeInfoArray, uint flags);
}
"@
    }
    # SDC_TOPOLOGY_EXTEND (0x4) | SDC_APPLY (0x80)
    $rc = [PixiDisplayTopology]::SetDisplayConfig(0, [IntPtr]::Zero, 0, [IntPtr]::Zero, 0x00000084)
    if ($rc -eq 0) { return $true }
  } catch {}
  try {
    Start-Process -FilePath 'DisplaySwitch.exe' -ArgumentList '/extend' -WindowStyle Hidden -ErrorAction SilentlyContinue
  } catch {}
  return $false
}

# Try extending displays first in case a second/virtual display is already attached.
try {
  $null = Enable-ExtendedDisplay
  Start-Sleep -Seconds 2
  if ((Get-ScreenCount) -ge 2) {
    Write-Host "  Extended onto existing second display ($(Get-ScreenCount) displays)." -ForegroundColor Green
    exit 0
  }
} catch {}

# Ensure the signed Virtual Display Driver files are downloaded locally.
$InfPath = Join-Path $DriverDir 'MttVDD.inf'
if (-not (Test-Path -LiteralPath $InfPath)) {
  New-Item -ItemType Directory -Force -Path $DriverDir | Out-Null
  $arch = if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') { 'ARM64' } else { 'x64' }
  $assetPattern = "VirtualDisplayDriver-$arch.Driver.Only.zip"
  Write-Host "  Downloading signed Virtual Display Driver ($arch) ..." -ForegroundColor Cyan

  $downloadUrl = ""
  try {
    $rel = (Invoke-WebRequest -UseBasicParsing 'https://api.github.com/repos/VirtualDrivers/Virtual-Display-Driver/releases/latest' -TimeoutSec 20).Content | ConvertFrom-Json
    $asset = $rel.assets | Where-Object { $_.name -ieq $assetPattern } | Select-Object -First 1
    if ($asset -and $asset.browser_download_url) {
      $downloadUrl = [string]$asset.browser_download_url
    }
  } catch {
    Write-Host "  Could not query GitHub releases API; using fallback URL." -ForegroundColor Yellow
  }
  if (-not $downloadUrl) {
    $downloadUrl = "https://github.com/VirtualDrivers/Virtual-Display-Driver/releases/download/26.12.3/$assetPattern"
  }

  $zipPath = Join-Path $DriverDir $assetPattern
  Invoke-WebRequest -UseBasicParsing -Uri $downloadUrl -OutFile $zipPath -TimeoutSec 60
  Expand-Archive -LiteralPath $zipPath -DestinationPath $DriverDir -Force
  Remove-Item -LiteralPath $zipPath -Force -ErrorAction SilentlyContinue

  # Locate MttVDD.inf even if nested in a subfolder
  if (-not (Test-Path -LiteralPath $InfPath)) {
    $foundInf = Get-ChildItem -LiteralPath $DriverDir -Recurse -Filter 'MttVDD.inf' | Select-Object -First 1
    if ($foundInf) { $InfPath = $foundInf.FullName }
  }
  if (-not (Test-Path -LiteralPath $InfPath)) {
    throw "MttVDD.inf was not found after extracting $assetPattern."
  }
}

# Driver installation requires Administrator privileges (single UAC prompt).
if (-not (Test-IsAdmin)) {
  if ($Elevated) {
    throw "Administrator privileges are required to install the Virtual Display Driver."
  }
  Write-Host "  Requesting Administrator permission to install the virtual second monitor ..." -ForegroundColor Yellow
  $proc = Start-Process -FilePath 'powershell.exe' -Verb RunAs -PassThru -Wait -ArgumentList @(
    '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $PSCommandPath,
    '-Elevated', '-DriverDir', $DriverDir
  )
  Start-Sleep -Seconds 2
  try {
    $null = Enable-ExtendedDisplay
    Start-Sleep -Seconds 2
  } catch {}
  if ($proc.ExitCode -ne 0) {
    exit $proc.ExitCode
  }
  if ((Get-ScreenCount) -ge 2) {
    Write-Host "  Virtual second monitor is ready ($(Get-ScreenCount) displays)." -ForegroundColor Green
  } else {
    Write-Host "  Virtual Display Driver installed. If Monitor 2 is not active yet, press Win+P -> Extend." -ForegroundColor Yellow
  }
  exit 0
}

# --- Elevated installation path ---
$InfDir = Split-Path -Parent $InfPath
$XmlSrc = Join-Path $InfDir 'vdd_settings.xml'
$VddCfgDir = 'C:\VirtualDisplayDriver'
$XmlDst = Join-Path $VddCfgDir 'vdd_settings.xml'
if ((Test-Path -LiteralPath $XmlSrc) -and -not (Test-Path -LiteralPath $XmlDst)) {
  New-Item -ItemType Directory -Force -Path $VddCfgDir | Out-Null
  Copy-Item -LiteralPath $XmlSrc -Destination $XmlDst -Force
}

Write-Host "  Staging driver package via pnputil ..." -ForegroundColor Cyan
& pnputil.exe /add-driver $InfPath /install | Out-Host

# Create the Root\MttVDD device node and bind the driver via Windows SetupAPI + newdev.dll.
Add-Type @"
using System;
using System.Runtime.InteropServices;
using System.Text;

public static class PixiVddInstaller {
  [StructLayout(LayoutKind.Sequential)]
  public struct SP_DEVINFO_DATA {
    public uint cbSize;
    public Guid ClassGuid;
    public uint DevInst;
    public IntPtr Reserved;
  }

  [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  static extern bool SetupDiGetINFClass(string infName, out Guid classGuid, StringBuilder className, uint classNameSize, out uint requiredSize);

  [DllImport("setupapi.dll", SetLastError = true)]
  static extern IntPtr SetupDiCreateDeviceInfoList(ref Guid classGuid, IntPtr hwndParent);

  [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  static extern bool SetupDiCreateDeviceInfo(IntPtr deviceInfoSet, string deviceName, ref Guid classGuid, string deviceDescription, IntPtr hwndParent, uint creationFlags, ref SP_DEVINFO_DATA deviceInfoData);

  [DllImport("setupapi.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  static extern bool SetupDiSetDeviceRegistryProperty(IntPtr deviceInfoSet, ref SP_DEVINFO_DATA deviceInfoData, uint property, byte[] propertyBuffer, uint propertyBufferSize);

  [DllImport("setupapi.dll", SetLastError = true)]
  static extern bool SetupDiCallClassInstaller(uint installFunction, IntPtr deviceInfoSet, ref SP_DEVINFO_DATA deviceInfoData);

  [DllImport("setupapi.dll", SetLastError = true)]
  static extern bool SetupDiDestroyDeviceInfoList(IntPtr deviceInfoSet);

  [DllImport("newdev.dll", CharSet = CharSet.Unicode, SetLastError = true)]
  static extern bool UpdateDriverForPlugAndPlayDevices(IntPtr hwndParent, string hardwareId, string fullInfPath, uint installFlags, out bool rebootRequired);

  public static int Install(string infPath, string hardwareId, bool createNode) {
    if (createNode) {
      Guid classGuid;
      StringBuilder className = new StringBuilder(64);
      uint reqSize;
      if (!SetupDiGetINFClass(infPath, out classGuid, className, (uint)className.Capacity, out reqSize)) {
        return Marshal.GetLastWin32Error();
      }
      IntPtr devInfoSet = SetupDiCreateDeviceInfoList(ref classGuid, IntPtr.Zero);
      if (devInfoSet == new IntPtr(-1)) {
        return Marshal.GetLastWin32Error();
      }
      try {
        SP_DEVINFO_DATA devData = new SP_DEVINFO_DATA();
        devData.cbSize = (uint)Marshal.SizeOf(typeof(SP_DEVINFO_DATA));
        if (!SetupDiCreateDeviceInfo(devInfoSet, className.ToString(), ref classGuid, null, IntPtr.Zero, 1 /*DICD_GENERATE_ID*/, ref devData)) {
          return Marshal.GetLastWin32Error();
        }
        // REG_MULTI_SZ requires double-null termination
        byte[] hwBytes = Encoding.Unicode.GetBytes(hardwareId + "\0\0");
        if (!SetupDiSetDeviceRegistryProperty(devInfoSet, ref devData, 1 /*SPDRP_HARDWAREID*/, hwBytes, (uint)hwBytes.Length)) {
          return Marshal.GetLastWin32Error();
        }
        if (!SetupDiCallClassInstaller(0x19 /*DIF_REGISTERDEVICE*/, devInfoSet, ref devData)) {
          return Marshal.GetLastWin32Error();
        }
      } finally {
        SetupDiDestroyDeviceInfoList(devInfoSet);
      }
    }

    bool rebootRequired;
    if (!UpdateDriverForPlugAndPlayDevices(IntPtr.Zero, hardwareId, infPath, 1 /*INSTALLFLAG_FORCE*/, out rebootRequired)) {
      return Marshal.GetLastWin32Error();
    }
    return 0;
  }
}
"@

$existingDev = Get-PnpDevice -ErrorAction SilentlyContinue | Where-Object { $_.InstanceId -like 'ROOT\DISPLAY\*' -or $_.FriendlyName -like '*Virtual Display*' -or $_.HardwareID -contains 'Root\MttVDD' } | Select-Object -First 1
$createNode = ($null -eq $existingDev)
Write-Host "  Registering Virtual Display Adapter (createNode=$createNode) ..." -ForegroundColor Cyan
$rc = [PixiVddInstaller]::Install($InfPath, 'Root\MttVDD', $createNode)
if ($rc -ne 0) {
  throw "Virtual Display Driver installation failed with Win32 error $rc."
}

# Switch Windows to Extend mode so Monitor 2 becomes active immediately.
try {
  $null = Enable-ExtendedDisplay
} catch {}

for ($i = 0; $i -lt 12; $i++) {
  Start-Sleep -Milliseconds 500
  if ((Get-ScreenCount) -ge 2) { break }
}

Write-Host "  Virtual Display Driver installed (detected displays: $(Get-ScreenCount))." -ForegroundColor Green
exit 0
