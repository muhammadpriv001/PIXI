param([switch]$Persistent)
$ErrorActionPreference = 'Stop'
try {
  [Console]::InputEncoding = New-Object System.Text.UTF8Encoding($false)
  [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
} catch {}

Add-Type @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

public static class PixiEmbed {
  public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

  [StructLayout(LayoutKind.Sequential)]
  public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }

  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc cb, IntPtr lParam);
  [DllImport("user32.dll")] public static extern bool IsWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr hWnd, StringBuilder sb, int max);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetClassName(IntPtr hWnd, StringBuilder sb, int max);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT r);
  [DllImport("user32.dll", EntryPoint = "GetWindowLongPtrW")] static extern IntPtr GetWindowLongPtr64(IntPtr hWnd, int nIndex);
  [DllImport("user32.dll", EntryPoint = "GetWindowLongW")] static extern IntPtr GetWindowLongPtr32(IntPtr hWnd, int nIndex);
  [DllImport("user32.dll", EntryPoint = "SetWindowLongPtrW")] static extern IntPtr SetWindowLongPtr64(IntPtr hWnd, int nIndex, IntPtr val);
  [DllImport("user32.dll", EntryPoint = "SetWindowLongW")] static extern IntPtr SetWindowLongPtr32(IntPtr hWnd, int nIndex, IntPtr val);
  [DllImport("user32.dll", SetLastError = true)] public static extern IntPtr SetParent(IntPtr child, IntPtr parent);
  [DllImport("user32.dll", SetLastError = true)] public static extern bool SetWindowPos(IntPtr hWnd, IntPtr after, int x, int y, int cx, int cy, uint flags);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int cmd);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr hWnd, uint msg, IntPtr w, IntPtr l);
  [DllImport("gdi32.dll")] public static extern IntPtr CreateRectRgn(int left, int top, int right, int bottom);
  [DllImport("user32.dll")] public static extern int SetWindowRgn(IntPtr hWnd, IntPtr hRgn, bool redraw);
  [DllImport("gdi32.dll")] public static extern bool DeleteObject(IntPtr hObject);
  [DllImport("user32.dll")] static extern IntPtr SetProcessDpiAwarenessContext(IntPtr ctx);
  [DllImport("shcore.dll")] static extern int SetProcessDpiAwareness(int awareness);
  [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] static extern bool SystemParametersInfo(uint action, uint param, ref RECT rect, uint winIni);

  [DllImport("user32.dll")] public static extern bool SetLayeredWindowAttributes(IntPtr hwnd, uint crKey, byte bAlpha, uint dwFlags);

  public static void ApplyAlpha(IntPtr child, int alpha) {
    if (!IsWindow(child)) return;
    try {
      int a = Math.Max(40, Math.Min(255, alpha));
      long ex = GetWindowLongPtr(child, -20).ToInt64();
      if (a < 255) {
        SetWindowLongPtr(child, -20, new IntPtr(ex | 0x80000L));
        SetLayeredWindowAttributes(child, 0, (byte)a, 0x2);
      } else {
        SetLayeredWindowAttributes(child, 0, 255, 0x2);
        SetWindowLongPtr(child, -20, new IntPtr(ex & ~0x80000L));
      }
    } catch {}
  }

  public static int[] WorkArea() {
    RECT r = new RECT();
    try {
      if (SystemParametersInfo(0x0030, 0, ref r, 0)) {
        return new int[] { r.Left, r.Top, r.Right, r.Bottom };
      }
    } catch {}
    return new int[] { 0, 0, 4096, 4096 };
  }

  // Visible intersection of a window with the desktop work area (above the
  // taskbar). Used to keep automation input inside the opened app window.
  public static int[] SafeBounds(IntPtr h) {
    int[] r = RectOf(h);
    int[] w = WorkArea();
    int l = Math.Max(r[0], w[0]);
    int t = Math.Max(r[1], w[1]);
    int rr = Math.Min(r[2], w[2]);
    int b = Math.Min(r[3], w[3]);
    if (rr <= l || b <= t) {
      l = Math.Max(r[0], w[0]); t = Math.Max(r[1], w[1]);
      rr = Math.Max(l + 1, r[2]); b = Math.Max(t + 1, r[3]);
    }
    return new int[] { l, t, rr, b };
  }

  public static void EnableDpiAwareness() {
    // Work in real physical pixels so reparented windows line up with the
    // browser viewport on scaled (125%, 150%, ...) displays.
    try { SetProcessDpiAwarenessContext(new IntPtr(-4)); } catch {}
    try { SetProcessDpiAwareness(2); } catch {}
    try { SetProcessDPIAware(); } catch {}
  }

  // Clip the reparented window to exactly the app box. A native child window
  // is only clipped by its parent's full client area, so applications that
  // enforce a minimum window size (Office, Steam, Chromium apps, ...) would
  // otherwise spill over the stage/voice panels. A window region keeps every
  // app inside its dedicated box.
  public static void ClipTo(IntPtr hWnd, int w, int h) {
    IntPtr rgn = CreateRectRgn(0, 0, Math.Max(1, w), Math.Max(1, h));
    if (rgn == IntPtr.Zero) return;
    if (SetWindowRgn(hWnd, rgn, true) == 0) { DeleteObject(rgn); }
  }
  public static void ClearClip(IntPtr hWnd) {
    SetWindowRgn(hWnd, IntPtr.Zero, true);
  }

  public static IntPtr GetWindowLongPtr(IntPtr h, int i) {
    return IntPtr.Size == 8 ? GetWindowLongPtr64(h, i) : GetWindowLongPtr32(h, i);
  }
  public static IntPtr SetWindowLongPtr(IntPtr h, int i, IntPtr v) {
    return IntPtr.Size == 8 ? SetWindowLongPtr64(h, i, v) : SetWindowLongPtr32(h, i, v);
  }

  public static string Text(IntPtr hWnd) {
    StringBuilder sb = new StringBuilder(512);
    GetWindowText(hWnd, sb, 512);
    return sb.ToString();
  }
  public static string Cls(IntPtr hWnd) {
    StringBuilder sb = new StringBuilder(256);
    GetClassName(hWnd, sb, 256);
    return sb.ToString();
  }
  public static int[] RectOf(IntPtr h) {
    RECT r;
    GetWindowRect(h, out r);
    return new int[] { r.Left, r.Top, r.Right, r.Bottom };
  }
  public static uint PidOf(IntPtr h) {
    uint pid;
    GetWindowThreadProcessId(h, out pid);
    return pid;
  }
  public static List<IntPtr> TopWindows() {
    List<IntPtr> list = new List<IntPtr>();
    EnumWindows(delegate(IntPtr h, IntPtr l) {
      if (!IsWindowVisible(h)) return true;
      if (Text(h).Length == 0) return true;
      RECT r;
      if (!GetWindowRect(h, out r)) return true;
      if (r.Right - r.Left < 80 || r.Bottom - r.Top < 60) return true;
      string c = Cls(h);
      if (c == "Shell_TrayWnd" || c == "Shell_SecondaryTrayWnd" || c == "Progman" || c == "WorkerW" || c == "Windows.UI.Core.CoreWindow") return true;
      list.Add(h);
      return true;
    }, IntPtr.Zero);
    return list;
  }

  public static int Embed(IntPtr child, IntPtr parent, int x, int y, int w, int h, out long origStyle, out long origEx, int alpha = 255) {
    origStyle = GetWindowLongPtr(child, -16).ToInt64();
    origEx = GetWindowLongPtr(child, -20).ToInt64();
    if (IsIconic(child)) ShowWindow(child, 9);
    IntPtr prev = SetParent(child, parent);
    if (prev == IntPtr.Zero) return Marshal.GetLastWin32Error();
    long style = origStyle & ~0x00CF0000L & ~0x80000000L;
    style = style | 0x40000000L | 0x10000000L | 0x04000000L | 0x02000000L;
    SetWindowLongPtr(child, -16, new IntPtr(style));
    long ex = origEx & ~0x00040000L & ~0x00000100L;
    SetWindowLongPtr(child, -20, new IntPtr(ex));
    SetWindowPos(child, IntPtr.Zero, x, y, w, h, 0x0010 | 0x0020 | 0x0040);
    ClipTo(child, w, h);
    ApplyAlpha(child, alpha);
    ShowWindow(child, 5);
    return 0;
  }
  public static bool Layout(IntPtr child, int x, int y, int w, int h, bool visible, int alpha = 255) {
    if (!IsWindow(child)) return false;
    if (!visible || w <= 0 || h <= 0) {
      ShowWindow(child, 0);
      return true;
    }
    ShowWindow(child, 8);
    bool ok = SetWindowPos(child, IntPtr.Zero, x, y, w, h, 0x0010 | 0x0040);
    ApplyAlpha(child, alpha);
    // Clip after resizing: Office/Chromium apps can reset their own window
    // region while handling WM_SIZE, so force ours again (and once more after
    // a short settle) to guarantee the app stays inside its box.
    ClipTo(child, w, h);
    System.Threading.Thread.Sleep(30);
    ClipTo(child, w, h);
    return ok;
  }
  public static bool DetachMaximize(IntPtr child, long origStyle, long origEx) {
    if (!IsWindow(child)) return false;
    ClearClip(child);
    SetParent(child, IntPtr.Zero);
    SetWindowLongPtr(child, -16, new IntPtr(origStyle));
    SetWindowLongPtr(child, -20, new IntPtr(origEx));
    SetWindowPos(child, IntPtr.Zero, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0020 | 0x0040);
    ShowWindow(child, 3);
    SetForegroundWindow(child);
    BringWindowToTop(child);
    return true;
  }
}
"@

if (-not ('PixiEmbed' -as [type])) { throw 'PixiEmbed type failed to load' }
[PixiEmbed]::EnableDpiAwareness()

$script:embedded = $null

function Get-ProcInfo([int]$procId) {
  try {
    $p = Get-Process -Id $procId -ErrorAction Stop
    $path = ''
    try { $path = [string]$p.Path } catch {}
    return @{ name = [string]$p.ProcessName; path = $path }
  } catch {
    return @{ name = ''; path = '' }
  }
}

function Find-AppWindow {
  param(
    [hashtable]$Before,
    [string]$Launch,
    [string]$MatchExe,
    [int]$LaunchedPid,
    [string]$Name,
    [int]$TimeoutSec = 22
  )
  $started = Get-Date
  $deadline = $started.AddSeconds($TimeoutSec)
  $matchLower = $MatchExe.ToLowerInvariant()
  $nameLower = $Name.ToLowerInvariant()
  while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 300
    $new = New-Object System.Collections.ArrayList
    foreach ($h in [PixiEmbed]::TopWindows()) {
      if (-not $Before.ContainsKey($h.ToInt64())) { [void]$new.Add($h) }
    }
    if ($new.Count -gt 0) {
      Start-Sleep -Milliseconds 450
      $fresh = New-Object System.Collections.ArrayList
      foreach ($h in [PixiEmbed]::TopWindows()) {
        if (-not $Before.ContainsKey($h.ToInt64())) { [void]$fresh.Add($h) }
      }
      if ($fresh.Count -gt 0) { $new = $fresh }

      $best = [IntPtr]::Zero
      $bestScore = -1.0
      foreach ($h in $new) {
        $r = [PixiEmbed]::RectOf($h)
        $area = [int64]($r[2] - $r[0]) * [int64]($r[3] - $r[1])
        if ($area -lt 20000) { continue }
        $wpid = [int][PixiEmbed]::PidOf($h)
        $pi = Get-ProcInfo $wpid
        if ($pi.name -match '^(electron|pixi)$') { continue }
        $cls = [PixiEmbed]::Cls($h)
        $title = [PixiEmbed]::Text($h)
        $score = 1.0
        if ($matchLower -and $pi.path -and ($pi.path.ToLowerInvariant() -eq $matchLower)) { $score = 100.0 }
        elseif ($LaunchedPid -gt 0 -and $wpid -eq $LaunchedPid) { $score = 90.0 }
        elseif ($matchLower -and $pi.path -and ($pi.path.ToLowerInvariant().StartsWith($matchLower))) { $score = 85.0 }
        elseif ($Launch -eq 'shell' -and $cls -eq 'ApplicationFrameWindow') { $score = 80.0 }
        elseif ($nameLower -and $title.ToLowerInvariant().Contains($nameLower)) { $score = 60.0 }
        # Prefer the real app window over splash screens and modal dialogs.
        if ($cls -eq '#32770' -or $cls -match 'splash') { $score -= 30.0 }
        $score = $score + [Math]::Min(40.0, $area / 50000.0)
        if ($score -gt $bestScore) { $bestScore = $score; $best = $h }
      }
      if ($best -ne [IntPtr]::Zero) { return $best }
    }

    # Launching an app that is already running usually just activates its
    # existing window instead of creating a new one. After a short grace
    # period, adopt an existing window matching the exe path or title.
    if (((Get-Date) - $started).TotalMilliseconds -ge 2800) {
      $bestExisting = [IntPtr]::Zero
      $bestExistingScore = 0.0
      foreach ($h in [PixiEmbed]::TopWindows()) {
        $r = [PixiEmbed]::RectOf($h)
        $area = [int64]($r[2] - $r[0]) * [int64]($r[3] - $r[1])
        if ($area -lt 20000) { continue }
        $wpid = [int][PixiEmbed]::PidOf($h)
        $pi = Get-ProcInfo $wpid
        if ($pi.name -match '^(electron|pixi|explorer|powershell|pwsh|conhost)$') { continue }
        $title = [PixiEmbed]::Text($h)
        $score = 0.0
        if ($matchLower -and $pi.path -and ($pi.path.ToLowerInvariant() -eq $matchLower)) { $score = 100.0 }
        elseif ($nameLower -and $title.ToLowerInvariant().Contains($nameLower)) { $score = 60.0 }
        if ($score -le 0) { continue }
        $score = $score + [Math]::Min(20.0, $area / 80000.0)
        if ($score -gt $bestExistingScore) { $bestExistingScore = $score; $bestExisting = $h }
      }
      if ($bestExisting -ne [IntPtr]::Zero) { return $bestExisting }
    }
  }
  # Last resort for exe launches: ask the launched process for its main window.
  if ($LaunchedPid -gt 0) {
    try {
      $p = Get-Process -Id $LaunchedPid -ErrorAction Stop
      if ($p.MainWindowHandle -ne 0) { return [IntPtr]$p.MainWindowHandle }
    } catch {}
  }
  return [IntPtr]::Zero
}

function Close-Embedded {
  if (-not $script:embedded) { return @{ ok = $true } }
  $e = $script:embedded
  $script:embedded = $null
  $h = [IntPtr][long]$e.hwnd
  $still = [PixiEmbed]::IsWindow($h)
  if ($still) {
    [void][PixiEmbed]::PostMessage($h, 0x0010, [IntPtr]::Zero, [IntPtr]::Zero)
    $deadline = (Get-Date).AddSeconds(2.5)
    while ((Get-Date) -lt $deadline) {
      Start-Sleep -Milliseconds 150
      if (-not [PixiEmbed]::IsWindow($h)) { $still = $false; break }
    }
  }
  if ($still) {
    $winPid = [int]$e.windowPid
    $launchPid = [int]$e.launchedPid
    $pi = Get-ProcInfo $winPid
    if ($pi.name -notmatch '^(ApplicationFrameHost|explorer)$') {
      try {
        if ($launchPid -gt 0 -and (Get-Process -Id $launchPid -ErrorAction SilentlyContinue)) {
          & taskkill /PID $launchPid /T /F 2>&1 | Out-Null
        }
        if ([PixiEmbed]::IsWindow($h) -and $winPid -gt 0) {
          & taskkill /PID $winPid /T /F 2>&1 | Out-Null
        }
      } catch { /* process already gone */ }
    }
  }
  return @{ ok = $true }
}

function Find-ProcessWindow {
  param([string]$MatchExe, [string]$Name, [int]$MinArea = 20000)
  $matchLower = $MatchExe.ToLowerInvariant()
  $nameLower = $Name.ToLowerInvariant()
  $best = [IntPtr]::Zero
  $bestScore = 0.0
  foreach ($h in [PixiEmbed]::TopWindows()) {
    $r = [PixiEmbed]::RectOf($h)
    $area = [int64]($r[2] - $r[0]) * [int64]($r[3] - $r[1])
    if ($area -lt $MinArea) { continue }
    $wpid = [int][PixiEmbed]::PidOf($h)
    $pi = Get-ProcInfo $wpid
    if ($pi.name -match '^(electron|pixi|explorer|powershell|pwsh|conhost)$') { continue }
    $cls = [PixiEmbed]::Cls($h)
    $title = [PixiEmbed]::Text($h)
    $score = 0.0
    if ($matchLower -and $pi.path -and ($pi.path.ToLowerInvariant() -eq $matchLower)) { $score = 100.0 }
    elseif ($matchLower -and $pi.path -and ($pi.path.ToLowerInvariant().StartsWith($matchLower))) { $score = 85.0 }
    elseif ($nameLower -and $title.ToLowerInvariant().Contains($nameLower)) { $score = 60.0 }
    if ($score -le 0) { continue }
    if ($cls -eq '#32770' -or $cls -match 'splash') { $score -= 25.0 }
    $score = $score + [Math]::Min(20.0, $area / 80000.0)
    if ($score -gt $bestScore) { $bestScore = $score; $best = $h }
  }
  return $best
}

function Recover-Embedded {
  param([int]$x, [int]$y, [int]$w, [int]$h)
  if (-not $script:embedded) { return $false }
  $e = $script:embedded
  $hw = Find-ProcessWindow -MatchExe ([string]$e.matchExe) -Name ([string]$e.name)
  if ($hw -eq [IntPtr]::Zero) { return $false }
  $origStyle = [int64]0
  $origEx = [int64]0
  $err = [PixiEmbed]::Embed($hw, [IntPtr][long]$e.parent, $x, $y, $w, $h, [ref]$origStyle, [ref]$origEx)
  if ($err -ne 0) { return $false }
  $script:embedded = @{
    hwnd = $hw.ToInt64()
    windowPid = [int][PixiEmbed]::PidOf($hw)
    launchedPid = [int]$e.launchedPid
    origStyle = $origStyle
    origEx = $origEx
    embedded = $true
    matchExe = [string]$e.matchExe
    name = [string]$e.name
    parent = [long]$e.parent
  }
  return $true
}

function Open-App($req) {
  $launch = [string]$req.launch
  if (-not $launch) { $launch = 'shell' }
  $exe = [string]$req.exe
  $matchExe = [string]$req.matchExe
  if (-not $matchExe -and $launch -eq 'exe') { $matchExe = $exe }
  $appId = [string]$req.appId
  $name = [string]$req.name
  $x = [int]$req.x; $y = [int]$req.y; $w = [int]$req.width; $h = [int]$req.height
  $parent = [IntPtr][long]$req.electronHwnd

  if ($script:embedded) { Close-Embedded | Out-Null }

  $before = @{}
  foreach ($wh in [PixiEmbed]::TopWindows()) { $before[$wh.ToInt64()] = $true }

  $launchedPid = 0
  if ($launch -eq 'exe') {
    if (-not $exe -or -not (Test-Path -LiteralPath $exe)) {
      return @{ ok = $false; error = "Application not found: $exe"; standalone = $false }
    }
    try {
      $wd = Split-Path -Path $exe -Parent
      $proc = Start-Process -FilePath $exe -WorkingDirectory $wd -PassThru -ErrorAction Stop
      if ($proc) { $launchedPid = [int]$proc.Id }
    } catch {
      return @{ ok = $false; error = ("Could not start application: " + $_.Exception.Message); standalone = $false }
    }
  } else {
    if (-not $appId) { return @{ ok = $false; error = 'Missing application identifier.'; standalone = $false } }
    try {
      Start-Process -FilePath 'explorer.exe' -ArgumentList "shell:AppsFolder\$appId" -ErrorAction Stop | Out-Null
    } catch {
      return @{ ok = $false; error = ("Could not start application: " + $_.Exception.Message); standalone = $false }
    }
  }

  $hwnd = Find-AppWindow -Before $before -Launch $launch -MatchExe $matchExe -LaunchedPid $launchedPid -Name $name -TimeoutSec 22
  if ($hwnd -eq [IntPtr]::Zero) {
    return @{ ok = $false; error = 'Could not find the application window.'; standalone = $true; hwnd = 0; pid = 0 }
  }

  # UWP / MSIX (Windows Store) applications host their UI in a shared frame
  # or packaged WinUI process and break when reparented into another app.
  # Leave them in their own normal window instead of trying to embed them.
  $preWinPid = [int][PixiEmbed]::PidOf($hwnd)
  $preCls = [PixiEmbed]::Cls($hwnd)
  $preInfo = Get-ProcInfo $preWinPid
  $prePath = ([string]$preInfo.path).ToLowerInvariant()
  if ($preCls -eq 'ApplicationFrameWindow' -or $prePath.Contains('\windowsapps\')) {
    try { [void][PixiEmbed]::ShowWindow($hwnd, 9); [void][PixiEmbed]::SetForegroundWindow($hwnd) } catch {}
    return @{ ok = $false; error = 'This application does not support embedding; it opened in its own window.'; standalone = $true; hwnd = $hwnd.ToInt64(); pid = $preWinPid }
  }

  $origStyle = [int64]0
  $origEx = [int64]0
  $alpha = 255
  if ($req.alpha -ne $null) { try { $alpha = [int]$req.alpha } catch { $alpha = 255 } }
  $err = [PixiEmbed]::Embed($hwnd, $parent, $x, $y, $w, $h, [ref]$origStyle, [ref]$origEx, $alpha)
  $nextPid = [int][PixiEmbed]::PidOf($hwnd)
  if ($err -ne 0) {
    try { [void][PixiEmbed]::ShowWindow($hwnd, 9); [void][PixiEmbed]::SetForegroundWindow($hwnd) } catch {}
    return @{ ok = $false; error = ("Could not embed application window (error $err)."); standalone = $true; hwnd = $hwnd.ToInt64(); pid = $nextPid }
  }

  $winPid = [int][PixiEmbed]::PidOf($hwnd)
  $title = [PixiEmbed]::Text($hwnd)
  $script:embedded = @{
    hwnd = $hwnd.ToInt64()
    windowPid = $winPid
    launchedPid = $launchedPid
    origStyle = $origStyle
    origEx = $origEx
    embedded = $true
    matchExe = $matchExe
    name = $name
    parent = $parent.ToInt64()
  }
  try { [void][PixiEmbed]::SetForegroundWindow($parent) } catch {}
  return @{ ok = $true; hwnd = $hwnd.ToInt64(); pid = $winPid; title = $title }
}

function Invoke-PixiEmbedCommand($req) {
  switch ([string]$req.cmd) {
    'ping' { return @{ ok = $true } }
    'open' { return Open-App $req }
    'layout' {
      if (-not $script:embedded) { return @{ ok = $true; embedded = $false } }
      $eh = [IntPtr][long]$script:embedded.hwnd
      $x = [int]$req.x; $y = [int]$req.y; $w = [int]$req.width; $h = [int]$req.height
      $visible = $true
      if ($req.visible -ne $null -and -not [bool]$req.visible) { $visible = $false }
      if ($w -le 0 -or $h -le 0) { $visible = $false }
      if (-not [PixiEmbed]::IsWindow($eh)) {
        # The embedded window closed itself (e.g. a splash screen or a modal
        # dialog that was answered). Adopt the real app window if it appeared.
        if ($visible -and (Recover-Embedded -x $x -y $y -w $w -h $h)) {
          return @{ ok = $true; embedded = $true }
        }
        $script:embedded = $null
        return @{ ok = $true; embedded = $false }
      }
      $alpha = 255
      if ($req.alpha -ne $null) { try { $alpha = [int]$req.alpha } catch { $alpha = 255 } }
      $null = [PixiEmbed]::Layout($eh, $x, $y, $w, $h, $visible, $alpha)
      return @{ ok = $true; embedded = $true }
    }
    'maximize' {
      if (-not $script:embedded) { return @{ ok = $false; error = 'No embedded application.' } }
      $e = $script:embedded
      $script:embedded = $null
      $eh = [IntPtr][long]$e.hwnd
      if (-not [PixiEmbed]::IsWindow($eh)) { return @{ ok = $false; error = 'Application window is no longer available.' } }
      $done = [PixiEmbed]::DetachMaximize($eh, [int64]$e.origStyle, [int64]$e.origEx)
      if (-not $done) { return @{ ok = $false; error = 'Could not open application window.' } }
      return @{ ok = $true }
    }
    'close' { return Close-Embedded }
    'bounds' {
      $h = [IntPtr]::Zero
      if ($req.hwnd) { try { $h = [IntPtr][long]$req.hwnd } catch { $h = [IntPtr]::Zero } }
      if ($h -eq [IntPtr]::Zero -and $script:embedded) { $h = [IntPtr][long]$script:embedded.hwnd }
      if ($h -eq [IntPtr]::Zero -or -not [PixiEmbed]::IsWindow($h)) { return @{ ok = $false; error = 'Application window is not available.' } }
      $b = [PixiEmbed]::SafeBounds($h)
      $w = [Math]::Max(1, $b[2] - $b[0]); $hgt = [Math]::Max(1, $b[3] - $b[1])
      $wp = [int][PixiEmbed]::PidOf($h)
      return @{ ok = $true; x = $b[0]; y = $b[1]; width = $w; height = $hgt; hwnd = $h.ToInt64(); pid = $wp }
    }
    default { return @{ ok = $false; error = ('Unknown command: ' + [string]$req.cmd) } }
  }
}

if ($Persistent) {
  while ($true) {
    $line = $null
    try { $line = [Console]::In.ReadLine() } catch { break }
    if ($null -eq $line) { break }
    if (-not $line.Trim()) { continue }
    $respId = $null
    $json = $null
    try {
      $req = $line | ConvertFrom-Json
      $respId = $req.id
      $res = Invoke-PixiEmbedCommand $req
      $res['id'] = $respId
      $json = ($res | ConvertTo-Json -Compress -Depth 6)
    } catch {
      $json = (@{ id = $respId; ok = $false; error = $_.Exception.Message } | ConvertTo-Json -Compress)
    }
    [Console]::Out.WriteLine($json)
    [Console]::Out.Flush()
  }
  # Electron closed its end of stdin: clean up any embedded application.
  if ($script:embedded) { Close-Embedded | Out-Null }
}
