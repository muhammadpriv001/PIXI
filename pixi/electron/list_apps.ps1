$ErrorActionPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch {}

# Well-known Windows folder ids used by Start Menu app ids.
$known = @{
  '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}' = (Join-Path $env:WINDIR 'System32')
  '{D65231B0-B2F1-4857-A4CE-A8E7C6EA7D27}' = (Join-Path $env:WINDIR 'SysWOW64')
  '{6D809377-6AF0-444B-8957-A3773F02200E}' = $env:ProgramFiles
  '{7C5A40EF-A0FB-4BFC-874A-C0F2E0B9FA8E}' = ${env:ProgramFiles(x86)}
  '{F38BF404-1D43-42F2-9305-67DE0B28FC23}' = $env:WINDIR
}

# Start Menu shortcuts give us a canonical exe (and icon) for Win32/alias apps.
$lnkMap = @{}
$shell = New-Object -ComObject WScript.Shell
$roots = @([Environment]::GetFolderPath('CommonPrograms'), [Environment]::GetFolderPath('Programs')) |
  Where-Object { $_ -and (Test-Path -LiteralPath $_) }
foreach ($root in $roots) {
  Get-ChildItem -LiteralPath $root -Filter *.lnk -Recurse -ErrorAction SilentlyContinue | ForEach-Object {
    $n = $_.BaseName.Trim().ToLowerInvariant()
    if (-not $n -or $lnkMap.ContainsKey($n)) { return }
    try {
      $t = [string]$shell.CreateShortcut($_.FullName).TargetPath
      if ($t -and $t.ToLowerInvariant().EndsWith('.exe') -and (Test-Path -LiteralPath $t)) { $lnkMap[$n] = $t }
    } catch {}
  }
}

# Map UWP package families to install locations for icon logos.
$pkgMap = @{}
Get-AppxPackage -ErrorAction SilentlyContinue | ForEach-Object {
  if ($_.PackageFamilyName -and $_.InstallLocation) {
    $pkgMap[[string]$_.PackageFamilyName] = [string]$_.InstallLocation
  }
}

$manifestCache = @{}
function Get-UwpLogoPath([string]$aumid) {
  $parts = $aumid -split '!', 2
  if ($parts.Count -lt 2) { return '' }
  $family = $parts[0]
  $aid = $parts[1]
  if (-not $pkgMap.ContainsKey($family)) { return '' }
  $loc = $pkgMap[$family]
  if (-not $manifestCache.ContainsKey($family)) {
    $entry = @{ Apps = @{}; Default = $null }
    $mp = Join-Path $loc 'AppxManifest.xml'
    if (Test-Path -LiteralPath $mp) {
      try {
        [xml]$xml = Get-Content -LiteralPath $mp -Raw
        foreach ($app in @($xml.Package.Applications.Application)) {
          $ve = $app.VisualElements
          $logo = ''
          if ($ve) {
            if ($ve.Square44x44Logo) { $logo = [string]$ve.Square44x44Logo }
            elseif ($ve.Square150x150Logo) { $logo = [string]$ve.Square150x150Logo }
            elseif ($ve.Logo) { $logo = [string]$ve.Logo }
          }
          $rec = @{ Id = [string]$app.Id; Logo = $logo }
          if ($rec.Id -and -not $entry.Apps.ContainsKey($rec.Id.ToLowerInvariant())) {
            $entry.Apps[$rec.Id.ToLowerInvariant()] = $rec
          }
          if (-not $entry.Default) { $entry.Default = $rec }
        }
      } catch {}
    }
    $manifestCache[$family] = $entry
  }
  $e = $manifestCache[$family]
  $rec = $e.Apps[$aid.ToLowerInvariant()]
  if (-not $rec) { $rec = $e.Default }
  if (-not $rec -or -not $rec.Logo) { return '' }
  $logo = $rec.Logo
  $full0 = Join-Path $loc $logo
  $dir = Split-Path -Path $full0 -Parent
  $base = [IO.Path]::GetFileNameWithoutExtension($logo)
  $ext = [IO.Path]::GetExtension($logo)
  $cands = @(
    (Join-Path $dir ($base + '.targetsize-48' + $ext)),
    (Join-Path $dir ($base + '.scale-200' + $ext)),
    (Join-Path $dir ($base + '.targetsize-32' + $ext)),
    (Join-Path $dir ($base + '.scale-100' + $ext)),
    $full0
  )
  foreach ($c in $cands) { if (Test-Path -LiteralPath $c) { return $c } }
  return ''
}

# Non-app entries: uninstallers/installers, runtimes/drivers, help/docs, admin consoles.
$junk = '(^|\b)(uninstall(er)?|installer|setup|redistributable|webview2 runtime|windows desktop runtime|desktop runtime|windows driver package|driver\s*&\s*support|graphics software\s*&\s*drivers|update service|error reporting|customer experience improvement|offline help viewer|help preferences|help|documentation|release notes|readme|faq|support center|manual|what is new|telemetry( dashboard| log)?|visual studio installer|install additional tools|windows software development kit|software development kit|application verifier|odbc data sources|language preferences|upload center|windows memory diagnostic|memory diagnostics tool|windows app cert kit|sample desktop apps|sample uwp apps|tools for desktop apps|tools for uwp apps|component reference|getting started|dokumentation|iscsi initiator|recovery drive|recoverydrive|steps recorder|administrative tools|windows tools|console|registry editor|system configuration|system information|task scheduler|event viewer|performance monitor|resource monitor|component services|print management|local security policy|windows defender firewall|task manager|disk clean-?up|defragment|certificate manager|computer management|magnifier|magnify|narrator|on-screen keyboard|voice access|live captions|module docs|command prompt for vs|native tools command prompt|cross tools command prompt|developer powershell for vs|developer command prompt|node\.js command prompt|database compare|spreadsheet compare|recording manager|license manager|ni launcher|windows back ?up|ni software|ni error|ni customer|ni help|ni update)\b'

# Entries the user does not want in the PIXI ribbon. Terminals, command-line
# shells and PowerShell consoles are handled by opencode instead.
$blocked = '^(game bar|xbox game bar|get started|node(\.js)?( js| command prompt)?|install additional tools for node\.js|uninstall node\.js|outlook( 2016)?|skype.*|snipping tool|spotify|terminal|windows terminal|command prompt|windows powershell.*|powershell.*|pwsh|git bash|git cmd|anaconda (powershell )?prompt|developer (command prompt|powershell) for vs|x(64|86)(_x(64|86))? (native|cross) tools command prompt for vs|wireless display( adapter)?|wsl( settings)?|ubuntu.*|python.*|ngrok)$'

$seenNames = @{}
$seenTargets = @{}
$out = New-Object System.Collections.ArrayList
foreach ($a in (Get-StartApps | Sort-Object Name)) {
  $name = ([string]$a.Name).Trim()
  $appId = ([string]$a.AppID).Trim()
  if (-not $name -or -not $appId) { continue }
  $nameKey = $name.ToLowerInvariant()
  if ($seenNames.ContainsKey($nameKey)) { continue }
  if ($name -eq 'Run') { continue }
  if ($name -match $junk) { continue }
  if ($name -match $blocked) { continue }

  $kind = ''
  $exe = ''
  $launch = ''
  if ($appId -match '^[A-Za-z]:\\.*\.exe$') {
    if (-not (Test-Path -LiteralPath $appId)) { continue }
    $kind = 'exe'; $exe = $appId; $launch = 'exe'
  } elseif ($appId -match '^\{([0-9A-Fa-f-]+)\}\\(.*\.exe)$') {
    $g = '{' + $Matches[1].ToUpperInvariant() + '}'
    $rel = $Matches[2]
    if (-not $known.ContainsKey($g)) { continue }
    $p = Join-Path $known[$g] $rel
    if (-not (Test-Path -LiteralPath $p)) { continue }
    $kind = 'exe'; $exe = $p; $launch = 'exe'
  } elseif ($appId.Contains('!')) {
    $kind = 'uwp'; $launch = 'shell'
  } elseif ($appId -match '^(https?|steam)://') {
    continue
  } elseif ($appId -match '\.(chm|pdf|html?|url|txt|rtf|msc)$') {
    continue
  } elseif ($appId -match '^([A-Za-z]:\\|\\\\)') {
    continue
  } elseif ($appId -match '^Microsoft\.AutoGenerated\.') {
    $kind = 'auto'; $launch = 'shell'
  } elseif ($appId -match '^[A-Za-z0-9_.]+$') {
    $kind = 'alias'; $launch = 'shell'
  } else {
    continue
  }

  # A few inbox aliases are shell-namespace entries that don't launch via AppsFolder.
  $aliasExe = @{
    'Microsoft.Windows.ControlPanel' = (Join-Path $env:WINDIR 'System32\control.exe')
    'Microsoft.Windows.Explorer' = (Join-Path $env:WINDIR 'explorer.exe')
    'Microsoft.WSL' = (Join-Path $env:WINDIR 'System32\wsl.exe')
  }

  $launchKey = if ($exe) { $exe.ToLowerInvariant() } else { $appId.ToLowerInvariant() }
  if ($seenTargets.ContainsKey($launchKey)) { continue }

  if ($kind -eq 'alias' -and $aliasExe.ContainsKey($appId) -and (Test-Path -LiteralPath $aliasExe[$appId])) {
    $kind = 'exe'; $exe = $aliasExe[$appId]; $launch = 'exe'
    $launchKey = $exe.ToLowerInvariant()
    if ($seenTargets.ContainsKey($launchKey)) { continue }
  }

  $iconPath = ''
  if ($kind -eq 'exe') { $iconPath = $exe }
  elseif ($kind -eq 'uwp') { $iconPath = Get-UwpLogoPath $appId }
  if (-not $iconPath -and $lnkMap.ContainsKey($nameKey)) { $iconPath = $lnkMap[$nameKey] }

  $seenNames[$nameKey] = $true
  $seenTargets[$launchKey] = $true
  $id = ($name -replace '[^A-Za-z0-9]+', '_').Trim('_').ToLowerInvariant()
  if (-not $id) { $id = 'app_' + $out.Count }
  [void]$out.Add([PSCustomObject]@{
    id = $id
    name = $name
    appId = $appId
    kind = $kind
    launch = $launch
    exe = $(if ($launch -eq 'exe') { $exe } else { '' })
    iconPath = $iconPath
  })
}

ConvertTo-Json -InputObject @($out) -Compress
