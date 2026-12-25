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
  [DllImport("gdi32.dll")] public static extern int CombineRgn(IntPtr hrgnDest, IntPtr hrgnSrc1, IntPtr hrgnSrc2, int fnCombineMode);
  [DllImport("user32.dll")] public static extern int SetWindowRgn(IntPtr hWnd, IntPtr hRgn, bool redraw);
  [DllImport("gdi32.dll")] public static extern bool DeleteObject(IntPtr hObject);
  [DllImport("user32.dll")] static extern IntPtr SetProcessDpiAwarenessContext(IntPtr ctx);
  [DllImport("shcore.dll")] static extern int SetProcessDpiAwareness(int awareness);
  [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] static extern bool SystemParametersInfo(uint action, uint param, ref RECT rect, uint winIni);
  [DllImport("user32.dll")] public static extern IntPtr GetShellWindow();
  [DllImport("user32.dll")] public static extern IntPtr GetDesktopWindow();
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern IntPtr FindWindow(string lpClassName, string lpWindowName);
  [DllImport("user32.dll")] static extern int GetSystemMetrics(int nIndex);
  [DllImport("user32.dll")] public static extern bool SetWindowDisplayAffinity(IntPtr hwnd, uint dwAffinity);
  [DllImport("user32.dll")] static extern bool SetCursorPos(int X, int Y);
  [DllImport("user32.dll")] static extern void mouse_event(uint dwFlags, int dx, int dy, int dwData, UIntPtr dwExtraInfo);
  [DllImport("user32.dll")] static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);
  [DllImport("user32.dll")] static extern short VkKeyScan(char ch);
  [DllImport("user32.dll")] public static extern IntPtr WindowFromPoint(POINT Point);
  [DllImport("user32.dll")] static extern bool InvalidateRect(IntPtr hWnd, IntPtr lpRect, bool bErase);
  [DllImport("user32.dll")] static extern IntPtr GetDC(IntPtr hWnd);
  [DllImport("user32.dll")] static extern int ReleaseDC(IntPtr hWnd, IntPtr hDC);
  [DllImport("gdi32.dll")] static extern int SetStretchBltMode(IntPtr hdc, int iStretchMode);
  [DllImport("gdi32.dll")] static extern bool SetBrushOrgEx(IntPtr hdc, int x, int y, IntPtr lppt);
  [DllImport("gdi32.dll")] static extern bool StretchBlt(IntPtr hdcDest, int xDest, int yDest, int wDest, int hDest, IntPtr hdcSrc, int xSrc, int ySrc, int wSrc, int hSrc, uint rop);
  [DllImport("gdi32.dll")] static extern bool BitBlt(IntPtr hdcDest, int xDest, int yDest, int wDest, int hDest, IntPtr hdcSrc, int xSrc, int ySrc, uint rop);
  [DllImport("gdi32.dll")] static extern IntPtr CreateCompatibleDC(IntPtr hdc);
  [DllImport("gdi32.dll")] static extern IntPtr CreateCompatibleBitmap(IntPtr hdc, int nWidth, int nHeight);
  [DllImport("gdi32.dll")] static extern IntPtr SelectObject(IntPtr hdc, IntPtr hgdiobj);
  [DllImport("gdi32.dll")] static extern bool DeleteDC(IntPtr hdc);
  [DllImport("gdi32.dll")] static extern IntPtr CreateSolidBrush(uint crColor);
  [DllImport("user32.dll")] static extern int FillRect(IntPtr hDC, ref RECT lprc, IntPtr hbr);
  [DllImport("user32.dll")] static extern IntPtr BeginPaint(IntPtr hWnd, IntPtr lpPaint);
  [DllImport("user32.dll")] static extern bool EndPaint(IntPtr hWnd, IntPtr lpPaint);

  public delegate bool MonitorEnumProc(IntPtr hMonitor, IntPtr hdcMonitor, ref RECT lprcMonitor, IntPtr dwData);

  [StructLayout(LayoutKind.Sequential)]
  public struct MONITORINFO {
    public uint cbSize;
    public RECT rcMonitor;
    public RECT rcWork;
    public uint dwFlags;
  }

  [StructLayout(LayoutKind.Sequential)]
  public struct CURSORINFO {
    public uint cbSize;
    public uint flags;
    public IntPtr hCursor;
    public POINT ptScreenPos;
  }

  [StructLayout(LayoutKind.Sequential)]
  public struct ICONINFO {
    [MarshalAs(UnmanagedType.Bool)] public bool fIcon;
    public int xHotspot;
    public int yHotspot;
    public IntPtr hbmMask;
    public IntPtr hbmColor;
  }

  [DllImport("user32.dll")] static extern bool EnumDisplayMonitors(IntPtr hdc, IntPtr lprcClip, MonitorEnumProc lpfnEnum, IntPtr dwData);
  [DllImport("user32.dll")] static extern bool GetMonitorInfo(IntPtr hMonitor, ref MONITORINFO lpmi);
  [DllImport("user32.dll")] static extern bool GetCursorInfo(ref CURSORINFO pci);
  [DllImport("user32.dll")] static extern bool GetIconInfo(IntPtr hIcon, out ICONINFO piconinfo);
  [DllImport("user32.dll")] static extern bool DrawIconEx(IntPtr hdc, int xLeft, int yTop, IntPtr hIcon, int cxWidth, int cyHeight, uint istepIfAniCur, IntPtr hbrFlickerFreeDraw, uint diFlags);

  // Returns { left, top, right, bottom, isSecondary (1 or 0) } for the second
  // (virtual) monitor used by NOCA, falling back to primary if only 1 exists.
  public static int[] GetSecondaryMonitorBounds() {
    RECT prim = new RECT();
    bool hasPrim = false;
    RECT sec = new RECT();
    bool hasSec = false;
    try {
      EnumDisplayMonitors(IntPtr.Zero, IntPtr.Zero, delegate(IntPtr hMon, IntPtr hdc, ref RECT r, IntPtr data) {
        MONITORINFO mi = new MONITORINFO();
        mi.cbSize = (uint)Marshal.SizeOf(typeof(MONITORINFO));
        if (GetMonitorInfo(hMon, ref mi)) {
          if ((mi.dwFlags & 1U) != 0) {
            if (!hasPrim) { prim = mi.rcMonitor; hasPrim = true; }
          } else {
            if (!hasSec) { sec = mi.rcMonitor; hasSec = true; }
          }
        }
        return true;
      }, IntPtr.Zero);
    } catch {}
    if (hasSec) {
      return new int[] { sec.Left, sec.Top, sec.Right, sec.Bottom, 1 };
    }
    if (hasPrim) {
      return new int[] { prim.Left, prim.Top, prim.Right, prim.Bottom, 0 };
    }
    return new int[] { 0, 0, Math.Max(1, GetSystemMetrics(0)), Math.Max(1, GetSystemMetrics(1)), 0 };
  }

  public static int[] GetSecondaryWorkArea() {
    RECT prim = new RECT();
    bool hasPrim = false;
    RECT sec = new RECT();
    bool hasSec = false;
    try {
      EnumDisplayMonitors(IntPtr.Zero, IntPtr.Zero, delegate(IntPtr hMon, IntPtr hdc, ref RECT r, IntPtr data) {
        MONITORINFO mi = new MONITORINFO();
        mi.cbSize = (uint)Marshal.SizeOf(typeof(MONITORINFO));
        if (GetMonitorInfo(hMon, ref mi)) {
          if ((mi.dwFlags & 1U) != 0) {
            if (!hasPrim) { prim = mi.rcWork; hasPrim = true; }
          } else {
            if (!hasSec) { sec = mi.rcWork; hasSec = true; }
          }
        }
        return true;
      }, IntPtr.Zero);
    } catch {}
    if (hasSec) {
      return new int[] { sec.Left, sec.Top, sec.Right, sec.Bottom, 1 };
    }
    if (hasPrim) {
      return new int[] { prim.Left, prim.Top, prim.Right, prim.Bottom, 0 };
    }
    int[] wa = WorkArea();
    return new int[] { wa[0], wa[1], wa[2], wa[3], 0 };
  }

  // Move any application window onto the second (virtual) monitor and maximize
  // it full-window without touching PIXI's Electron window on Monitor 1.
  public static bool MoveAndMaximizeOnSecondMonitor(IntPtr hWnd) {
    if (!IsWindow(hWnd)) return false;
    int[] wa = GetSecondaryWorkArea();
    int wl = wa[0];
    int wt = wa[1];
    int ww = Math.Max(320, wa[2] - wa[0]);
    int wh = Math.Max(240, wa[3] - wa[1]);
    try {
      // Restore first if minimized or currently maximized on Monitor 1 so
      // SetWindowPos moves it cleanly onto Monitor 2 before maximizing there.
      ShowWindow(hWnd, 9); // SW_RESTORE
      SetWindowPos(hWnd, IntPtr.Zero, wl, wt, ww, wh, 0x0010 | 0x0004 | 0x0020); // SWP_NOACTIVATE | SWP_NOZORDER | SWP_FRAMECHANGED
      ShowWindow(hWnd, 3); // SW_MAXIMIZE
      return true;
    } catch {
      return false;
    }
  }

  [DllImport("Magnification.dll", CallingConvention = CallingConvention.StdCall)] static extern bool MagInitialize();
  [DllImport("Magnification.dll", CallingConvention = CallingConvention.StdCall)] static extern bool MagUninitialize();
  [DllImport("Magnification.dll", CallingConvention = CallingConvention.StdCall)] static extern bool MagSetWindowSource(IntPtr hwnd, RECT rect);
  [DllImport("Magnification.dll", CallingConvention = CallingConvention.StdCall)] static extern bool MagSetWindowTransform(IntPtr hwnd, ref MAGTRANSFORM pTransform);
  [DllImport("Magnification.dll", CallingConvention = CallingConvention.StdCall)] static extern bool MagSetWindowFilterList(IntPtr hwnd, int dwFilterMode, int count, IntPtr[] pHWND);

  [StructLayout(LayoutKind.Sequential)]
  public struct MAGTRANSFORM {
    public float m00, m10, m20;
    public float m01, m11, m21;
    public float m02, m12, m22;
  }

  [DllImport("user32.dll", SetLastError = true)] public static extern bool SetLayeredWindowAttributes(IntPtr hwnd, uint crKey, byte bAlpha, uint dwFlags);

  /* --- scaled app preview (AR zoom-out) --- */
  public delegate IntPtr WndProcDelegate(IntPtr hwnd, uint msg, IntPtr wParam, IntPtr lParam);

  [StructLayout(LayoutKind.Sequential)]
  public struct POINT { public int X; public int Y; }

  [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
  public struct WNDCLASSEX {
    public uint cbSize;
    public uint style;
    public IntPtr lpfnWndProc;
    public int cbClsExtra;
    public int cbWndExtra;
    public IntPtr hInstance;
    public IntPtr hIcon;
    public IntPtr hCursor;
    public IntPtr hbrBackground;
    public string lpszMenuName;
    public string lpszClassName;
    public IntPtr hIconSm;
  }

  [StructLayout(LayoutKind.Sequential)]
  public struct DWM_THUMBNAIL_PROPERTIES {
    public uint dwFlags;
    public RECT rcDestination;
    public RECT rcSource;
    public byte opacity;
    [MarshalAs(UnmanagedType.Bool)] public bool fVisible;
    [MarshalAs(UnmanagedType.Bool)] public bool fSourceClientAreaOnly;
  }

  [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)] public static extern ushort RegisterClassEx(ref WNDCLASSEX lpwcx);
  [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)] public static extern IntPtr CreateWindowEx(uint dwExStyle, string lpClassName, string lpWindowName, uint dwStyle, int x, int y, int nWidth, int nHeight, IntPtr hWndParent, IntPtr hMenu, IntPtr hInstance, IntPtr lpParam);
  [DllImport("user32.dll")] public static extern bool DestroyWindow(IntPtr hWnd);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern IntPtr DefWindowProc(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);
  [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] public static extern IntPtr GetModuleHandle(string lpModuleName);
  [DllImport("user32.dll")] public static extern bool GetClientRect(IntPtr hWnd, out RECT lpRect);
  [DllImport("user32.dll")] public static extern bool ClientToScreen(IntPtr hWnd, ref POINT lpPoint);
  [DllImport("user32.dll")] public static extern bool ScreenToClient(IntPtr hWnd, ref POINT lpPoint);
  [DllImport("user32.dll")] public static extern IntPtr SetFocus(IntPtr hWnd);
  [DllImport("dwmapi.dll")] public static extern int DwmRegisterThumbnail(IntPtr hwndDestination, IntPtr hwndSource, out IntPtr phThumbnailId);
  [DllImport("dwmapi.dll")] public static extern int DwmUnregisterThumbnail(IntPtr hThumbnailId);
  [DllImport("dwmapi.dll")] public static extern int DwmUpdateThumbnailProperties(IntPtr hThumbnailId, ref DWM_THUMBNAIL_PROPERTIES ptnProperties);
  [DllImport("user32.dll")] public static extern IntPtr ChildWindowFromPointEx(IntPtr hwndParent, POINT pt, uint flags);

  [StructLayout(LayoutKind.Sequential)]
  public struct MSG {
    public IntPtr hwnd;
    public uint message;
    public IntPtr wParam;
    public IntPtr lParam;
    public uint time;
    public POINT pt;
    public uint lPrivate;
  }

  [StructLayout(LayoutKind.Sequential)]
  public struct GUITHREADINFO {
    public uint cbSize;
    public uint flags;
    public IntPtr hwndActive;
    public IntPtr hwndFocus;
    public IntPtr hwndCapture;
    public IntPtr hwndMenuOwner;
    public IntPtr hwndMoveSize;
    public IntPtr hwndCaret;
    public RECT rcCaret;
  }

  [DllImport("user32.dll")] static extern bool PeekMessage(out MSG lpMsg, IntPtr hWnd, uint wMsgFilterMin, uint wMsgFilterMax, uint wRemoveMsg);
  [DllImport("user32.dll")] static extern bool TranslateMessage(ref MSG lpMsg);
  [DllImport("user32.dll")] static extern IntPtr DispatchMessage(ref MSG lpMsg);
  [DllImport("user32.dll")] static extern bool GetGUIThreadInfo(uint idThread, ref GUITHREADINFO lpgui);

  static WndProcDelegate _thumbProc;
  static IntPtr _thumbHost = IntPtr.Zero;
  static IntPtr _thumbSrc = IntPtr.Zero;
  static IntPtr _thumbId = IntPtr.Zero;
  static int _thumbW = 1;
  static int _thumbH = 1;
  static bool _thumbDesktop = false;
  static int _deskX = 0, _deskY = 0, _deskW = 1, _deskH = 1;
  static IntPtr _thumbParent = IntPtr.Zero;
  static IntPtr _magChild = IntPtr.Zero;
  static long _lastDeskRender = 0;
  static readonly long _deskTargetInterval = 1250000; // ~8 FPS (100ns ticks) — smooth & low CPU
  static readonly long _deskMaxInterval = 10000000;   // slow-frame backoff ceiling (1.0s)
  static readonly long _deskFailInterval = 50000000;  // failure backoff ceiling (5.0s)
  static long _deskIntervalTicks = 1250000;
  static int _deskFailCount = 0;
  static bool _deskRendering = false;
  static IntPtr _lastCursorHandle = IntPtr.Zero;
  static int _lastCursorHotX = 0;
  static int _lastCursorHotY = 0;

  // Persistent GDI resources for the desktop preview. Recreated only when the
  // desktop or host client size changes; never per frame.
  static IntPtr _capDc = IntPtr.Zero, _capBmp = IntPtr.Zero, _capOld = IntPtr.Zero;
  static int _capW = 0, _capH = 0;
  static IntPtr _bufDc = IntPtr.Zero, _bufBmp = IntPtr.Zero, _bufOld = IntPtr.Zero;
  static int _bufW = 0, _bufH = 0;

  static void ReleaseCaptureBuffer() {
    try {
      if (_capDc != IntPtr.Zero && _capOld != IntPtr.Zero) SelectObject(_capDc, _capOld);
      if (_capBmp != IntPtr.Zero) DeleteObject(_capBmp);
      if (_capDc != IntPtr.Zero) DeleteDC(_capDc);
    } catch {}
    _capDc = IntPtr.Zero; _capBmp = IntPtr.Zero; _capOld = IntPtr.Zero;
    _capW = 0; _capH = 0;
  }

  static void ReleaseBackBuffer() {
    try {
      if (_bufDc != IntPtr.Zero && _bufOld != IntPtr.Zero) SelectObject(_bufDc, _bufOld);
      if (_bufBmp != IntPtr.Zero) DeleteObject(_bufBmp);
      if (_bufDc != IntPtr.Zero) DeleteDC(_bufDc);
    } catch {}
    _bufDc = IntPtr.Zero; _bufBmp = IntPtr.Zero; _bufOld = IntPtr.Zero;
    _bufW = 0; _bufH = 0;
  }

  static void ReleaseDesktopBuffers() {
    ReleaseCaptureBuffer();
    ReleaseBackBuffer();
  }

  static bool EnsureCaptureBuffer(IntPtr hdcScreen, int vw, int vh) {
    if (_capDc != IntPtr.Zero && _capW == vw && _capH == vh) return true;
    ReleaseCaptureBuffer();
    IntPtr dc = CreateCompatibleDC(hdcScreen);
    IntPtr bmp = CreateCompatibleBitmap(hdcScreen, vw, vh);
    if (dc == IntPtr.Zero || bmp == IntPtr.Zero) {
      if (bmp != IntPtr.Zero) DeleteObject(bmp);
      if (dc != IntPtr.Zero) DeleteDC(dc);
      return false;
    }
    IntPtr old = SelectObject(dc, bmp);
    _capDc = dc; _capBmp = bmp; _capOld = old;
    _capW = vw; _capH = vh;
    return true;
  }

  static bool EnsureBackBuffer(IntPtr hdcScreen, int w, int h) {
    if (_bufDc != IntPtr.Zero && _bufW == w && _bufH == h) return true;
    ReleaseBackBuffer();
    IntPtr dc = CreateCompatibleDC(hdcScreen);
    IntPtr bmp = CreateCompatibleBitmap(hdcScreen, w, h);
    if (dc == IntPtr.Zero || bmp == IntPtr.Zero) {
      if (bmp != IntPtr.Zero) DeleteObject(bmp);
      if (dc != IntPtr.Zero) DeleteDC(dc);
      return false;
    }
    IntPtr old = SelectObject(dc, bmp);
    SetStretchBltMode(dc, 3); // COLORONCOLOR (fast, low-CPU GDI downscale)
    _bufDc = dc; _bufBmp = bmp; _bufOld = old;
    _bufW = w; _bufH = h;
    return true;
  }

  /* Pump the helper thread's Win32 message queue. The persistent PowerShell
     loop waits on stdin, so without this the thumbnail host never receives
     mouse/keyboard/paint messages and the embedded app appears frozen. */
  public static void RenderDesktopThumb() {
    if (_deskRendering) return;
    if (!_thumbDesktop || _thumbHost == IntPtr.Zero || !IsWindow(_thumbHost)) return;
    if (!IsWindowVisible(_thumbHost)) return;
    if (_thumbParent != IntPtr.Zero && IsWindow(_thumbParent) && IsIconic(_thumbParent)) return;
    RECT rc; GetClientRect(_thumbHost, out rc);
    int w = rc.Right - rc.Left;
    int h = rc.Bottom - rc.Top;
    if (w < 4 || h < 4) return;
    int vw = Math.Max(1, _deskW);
    int vh = Math.Max(1, _deskH);

    _deskRendering = true;
    IntPtr hdcScreen = IntPtr.Zero;
    IntPtr hdcDest = IntPtr.Zero;
    try {
      hdcScreen = GetDC(IntPtr.Zero);
      if (hdcScreen == IntPtr.Zero) { _deskFailCount++; return; }
      // Capture the second (NOCA) monitor into a persistent RAM bitmap, draw the
      // live mouse cursor when it is on that monitor, stretch-fit the frame
      // edge-to-edge into the persistent backbuffer, then present atomically.
      if (!EnsureCaptureBuffer(hdcScreen, vw, vh)) { _deskFailCount++; return; }
      if (!EnsureBackBuffer(hdcScreen, w, h)) { _deskFailCount++; return; }
      if (!BitBlt(_capDc, 0, 0, vw, vh, hdcScreen, _deskX, _deskY, 0x00CC0020 /*SRCCOPY*/)) {
        _deskFailCount++;
        return;
      }

      // Composite live cursor so the user can watch NOCA working on Monitor 2.
      // Cache hotspot by cursor handle to avoid per-frame GDI bitmap allocations.
      try {
        CURSORINFO ci = new CURSORINFO();
        ci.cbSize = (uint)Marshal.SizeOf(typeof(CURSORINFO));
        if (GetCursorInfo(ref ci) && (ci.flags & 1U) != 0 && ci.hCursor != IntPtr.Zero) {
          int cx = ci.ptScreenPos.X;
          int cy = ci.ptScreenPos.Y;
          if (cx >= _deskX && cx < _deskX + vw && cy >= _deskY && cy < _deskY + vh) {
            if (ci.hCursor != _lastCursorHandle) {
              _lastCursorHandle = ci.hCursor;
              _lastCursorHotX = 0;
              _lastCursorHotY = 0;
              ICONINFO ii;
              if (GetIconInfo(ci.hCursor, out ii)) {
                _lastCursorHotX = ii.xHotspot;
                _lastCursorHotY = ii.yHotspot;
                if (ii.hbmMask != IntPtr.Zero) DeleteObject(ii.hbmMask);
                if (ii.hbmColor != IntPtr.Zero) DeleteObject(ii.hbmColor);
              }
            }
            DrawIconEx(_capDc, (cx - _deskX) - _lastCursorHotX, (cy - _deskY) - _lastCursorHotY, ci.hCursor, 0, 0, 0, IntPtr.Zero, 0x0003 /*DI_NORMAL*/);
          }
        }
      } catch {}

      // Completely fit the second desktop inside the application viewport.
      StretchBlt(_bufDc, 0, 0, w, h, _capDc, 0, 0, vw, vh, 0x00CC0020 /*SRCCOPY*/);

      hdcDest = GetDC(_thumbHost);
      if (hdcDest != IntPtr.Zero) {
        BitBlt(hdcDest, 0, 0, w, h, _bufDc, 0, 0, 0x00CC0020 /*SRCCOPY*/);
        ReleaseDC(_thumbHost, hdcDest);
        hdcDest = IntPtr.Zero;
      }
      _deskFailCount = 0;
    } catch {
      _deskFailCount++;
    } finally {
      if (hdcDest != IntPtr.Zero) ReleaseDC(_thumbHost, hdcDest);
      if (hdcScreen != IntPtr.Zero) ReleaseDC(IntPtr.Zero, hdcScreen);
      _deskRendering = false;
    }
  }

  static void PaintDesktopFrame(IntPtr hwnd, IntPtr hdc) {
    if (hdc == IntPtr.Zero) return;
    RECT rc; GetClientRect(hwnd, out rc);
    int w = Math.Max(1, rc.Right - rc.Left);
    int h = Math.Max(1, rc.Bottom - rc.Top);
    if (_bufDc != IntPtr.Zero && _bufW > 0 && _bufH > 0) {
      if (_bufW == w && _bufH == h) {
        BitBlt(hdc, 0, 0, w, h, _bufDc, 0, 0, 0x00CC0020 /*SRCCOPY*/);
      } else {
        StretchBlt(hdc, 0, 0, w, h, _bufDc, 0, 0, _bufW, _bufH, 0x00CC0020 /*SRCCOPY*/);
      }
    } else {
      IntPtr brush = CreateSolidBrush(0x000b0706);
      FillRect(hdc, ref rc, brush);
      DeleteObject(brush);
    }
  }

  public static void PumpMessages() {
    try {
      MSG msg;
      int guard = 0;
      while (guard++ < 256 && PeekMessage(out msg, IntPtr.Zero, 0, 0, 1)) {
        if (msg.message == 0x0012) break; // WM_QUIT
        TranslateMessage(ref msg);
        DispatchMessage(ref msg);
      }
      if (_thumbDesktop) {
        long now = DateTime.Now.Ticks;
        // Back off if rendering is failing or was slow; skip feed instead of crashing.
        long interval = _deskIntervalTicks;
        if (_deskFailCount > 0) interval = Math.Min(_deskFailInterval, interval * (1 + _deskFailCount)); // up to 5s
        if (_lastDeskRender == 0 || now - _lastDeskRender >= interval) {
          _lastDeskRender = now;
          long started = DateTime.Now.Ticks;
          try { RenderDesktopThumb(); } catch { _deskFailCount++; }
          long elapsed = DateTime.Now.Ticks - started;
          if (elapsed > 500000) {
            // Slow frame (>50ms): ease off toward _deskMaxInterval (1s).
            _deskIntervalTicks = Math.Min(_deskMaxInterval, Math.Max(_deskIntervalTicks, elapsed * 3));
          } else if (_deskFailCount == 0 && _deskIntervalTicks > _deskTargetInterval) {
            // Healthy frames: recover gradually toward ~8 FPS.
            _deskIntervalTicks = Math.Max(_deskTargetInterval, _deskIntervalTicks - 50000);
          }
        }
      }
    } catch {}
  }

  static IntPtr _thumbFocus = IntPtr.Zero;

  // Convert host client coordinates (the scaled thumbnail box) to the matching
  // client point of the source window, which renders at its full virtual size.
  static void HostToSourceClient(int x, int y, out int sx, out int sy) {
    RECT rc;
    GetClientRect(_thumbHost, out rc);
    int cw = Math.Max(1, rc.Right - rc.Left);
    int ch = Math.Max(1, rc.Bottom - rc.Top);
    sx = (int)Math.Round((double)x * _thumbW / cw);
    sy = (int)Math.Round((double)y * _thumbH / ch);
    if (sx < 0) sx = 0;
    if (sy < 0) sy = 0;
    if (sx >= _thumbW) sx = _thumbW - 1;
    if (sy >= _thumbH) sy = _thumbH - 1;
  }

  static void HostToDesktopScreen(int x, int y, out int sx, out int sy) {
    RECT rc;
    GetClientRect(_thumbHost, out rc);
    int cw = Math.Max(1, rc.Right - rc.Left);
    int ch = Math.Max(1, rc.Bottom - rc.Top);
    double scale = Math.Min((double)cw / (double)_deskW, (double)ch / (double)_deskH);
    int dw = Math.Max(1, (int)Math.Round(_deskW * scale));
    int dh = Math.Max(1, (int)Math.Round(_deskH * scale));
    int dx = (cw - dw) / 2;
    int dy = (ch - dh) / 2;
    int lx = x - dx; if (lx < 0) lx = 0; if (lx > dw) lx = dw;
    int ly = y - dy; if (ly < 0) ly = 0; if (ly > dh) ly = dh;
    sx = _deskX + (int)Math.Round((double)lx * _deskW / Math.Max(1, dw));
    sy = _deskY + (int)Math.Round((double)ly * _deskH / Math.Max(1, dh));
  }

  static IntPtr DeepestChildAtSourceClient(int sx, int sy, out int localX, out int localY) {
    IntPtr target = _thumbSrc;
    POINT screenPt;
    screenPt.X = sx;
    screenPt.Y = sy;
    ClientToScreen(_thumbSrc, ref screenPt);
    for (int i = 0; i < 10; i++) {
      POINT cp = screenPt;
      ScreenToClient(target, ref cp);
      // CWP_SKIPINVISIBLE | CWP_SKIPDISABLED | CWP_SKIPTRANSPARENT
      IntPtr child = ChildWindowFromPointEx(target, cp, 0x0001 | 0x0002 | 0x0004);
      if (child == IntPtr.Zero || child == target) break;
      target = child;
    }
    POINT lp = screenPt;
    ScreenToClient(target, ref lp);
    localX = lp.X;
    localY = lp.Y;
    return target;
  }

  static IntPtr SourceFocusWindow() {
    try {
      uint pid;
      uint tid = GetWindowThreadProcessId(_thumbSrc, out pid);
      if (tid != 0) {
        GUITHREADINFO g = new GUITHREADINFO();
        g.cbSize = (uint)Marshal.SizeOf(typeof(GUITHREADINFO));
        if (GetGUIThreadInfo(tid, ref g) && g.hwndFocus != IntPtr.Zero) return g.hwndFocus;
      }
    } catch {}
    if (_thumbFocus != IntPtr.Zero && IsWindow(_thumbFocus)) return _thumbFocus;
    return _thumbSrc;
  }

  static void SendDesktopMouse(uint msg, IntPtr wParam, IntPtr lParam) {
    int x = (short)(lParam.ToInt64() & 0xFFFF);
    int y = (short)((lParam.ToInt64() >> 16) & 0xFFFF);
    int sx, sy;
    if (msg == 0x020A) { // WM_MOUSEWHEEL: screen coords in lParam
      POINT p;
      p.X = (short)(lParam.ToInt64() & 0xFFFF);
      p.Y = (short)((lParam.ToInt64() >> 16) & 0xFFFF);
      ScreenToClient(_thumbHost, ref p);
      HostToDesktopScreen(p.X, p.Y, out sx, out sy);
    } else {
      HostToDesktopScreen(x, y, out sx, out sy);
    }
    POINT screenPt; screenPt.X = sx; screenPt.Y = sy;
    // Map to the real window at the desktop position without moving the cursor.
    IntPtr target = WindowFromPoint(screenPt);
    if (target == IntPtr.Zero) return;
    // Don't forward into our own host/parent.
    if (target == _thumbHost || target == _thumbParent || target == _magChild) return;
    for (int i = 0; i < 10; i++) {
      POINT cp = screenPt; ScreenToClient(target, ref cp);
      IntPtr child = ChildWindowFromPointEx(target, cp, 0x0001 | 0x0002 | 0x0004);
      if (child == IntPtr.Zero || child == target) break;
      if (child == _thumbHost || child == _thumbParent || child == _magChild) break;
      target = child;
    }
    POINT lp = screenPt; ScreenToClient(target, ref lp);
    if (msg == 0x0201 || msg == 0x0204 || msg == 0x0207) {
      try { SetFocus(_thumbHost); } catch {}
      _thumbFocus = target;
    }
    long packed;
    if (msg == 0x020A) {
      packed = (long)(((long)(screenPt.Y & 0xFFFF) << 16) | ((long)screenPt.X & 0xFFFF));
    } else {
      packed = (long)(((long)(lp.Y & 0xFFFF) << 16) | ((long)lp.X & 0xFFFF));
    }
    try { PostMessage(target, msg, wParam, new IntPtr(packed)); } catch {}
  }

  static IntPtr ThumbHostProc(IntPtr hwnd, uint msg, IntPtr wParam, IntPtr lParam) {
    try {
      if (msg == 0x0014) return new IntPtr(1); // WM_ERASEBKGND
      if (msg == 0x000F) { // WM_PAINT
        if (!_thumbDesktop) return DefWindowProc(hwnd, msg, wParam, lParam);
        IntPtr ps = Marshal.AllocHGlobal(128);
        IntPtr hdc = IntPtr.Zero;
        try {
          hdc = BeginPaint(hwnd, ps);
          PaintDesktopFrame(hwnd, hdc);
        } finally {
          try { if (ps != IntPtr.Zero) EndPaint(hwnd, ps); } catch {}
          if (ps != IntPtr.Zero) Marshal.FreeHGlobal(ps);
        }
        return IntPtr.Zero;
      }
      if (msg == 0x0087) return new IntPtr(0x8F); // WM_GETDLGCODE
      if (_thumbSrc == IntPtr.Zero) return DefWindowProc(hwnd, msg, wParam, lParam);
      if (msg >= 0x0200 && msg <= 0x020E) {
        if (_thumbDesktop) {
          // Desktop preview is view-only: do not forward/synthesize input, which
          // can break normal mouse/keyboard behavior across the system.
          return DefWindowProc(hwnd, msg, wParam, lParam);
        }
        if (msg == 0x0201 || msg == 0x0204 || msg == 0x0207) { try { SetFocus(hwnd); } catch {} }
        int sx, sy;
        if (msg == 0x020A) { // WM_MOUSEWHEEL: lParam is already in screen coordinates
          POINT p;
          p.X = (short)(lParam.ToInt64() & 0xFFFF);
          p.Y = (short)((lParam.ToInt64() >> 16) & 0xFFFF);
          ScreenToClient(hwnd, ref p);
          HostToSourceClient(p.X, p.Y, out sx, out sy);
        } else {
          int x = (short)(lParam.ToInt64() & 0xFFFF);
          int y = (short)((lParam.ToInt64() >> 16) & 0xFFFF);
          HostToSourceClient(x, y, out sx, out sy);
        }
        int lx, ly;
        IntPtr target = DeepestChildAtSourceClient(sx, sy, out lx, out ly);
        if (msg == 0x0201 || msg == 0x0202 || msg == 0x0204 || msg == 0x0205) {
          _thumbFocus = target;
        }
        long packed;
        if (msg == 0x020A) {
          POINT sp;
          sp.X = sx;
          sp.Y = sy;
          ClientToScreen(_thumbSrc, ref sp);
          packed = (uint)(((sp.Y & 0xFFFF) << 16) | (sp.X & 0xFFFF));
        } else {
          packed = (uint)(((ly & 0xFFFF) << 16) | (lx & 0xFFFF));
        }
        IntPtr lp = new IntPtr(packed);
        PostMessage(target, msg, wParam, lp);
        return IntPtr.Zero;
      }
      if (msg >= 0x0100 && msg <= 0x0107) {
        if (_thumbDesktop) {
          return DefWindowProc(hwnd, msg, wParam, lParam);
        }
        PostMessage(SourceFocusWindow(), msg, wParam, lParam);
        return IntPtr.Zero;
      }
    } catch {}
    return DefWindowProc(hwnd, msg, wParam, lParam);
  }

  static void EnsureThumbClass() {
    if (_thumbProc != null) return;
    _thumbProc = new WndProcDelegate(ThumbHostProc);
    WNDCLASSEX wc = new WNDCLASSEX();
    wc.cbSize = (uint)Marshal.SizeOf(typeof(WNDCLASSEX));
    wc.style = 0x0008; // CS_DBLCLKS
    wc.lpfnWndProc = Marshal.GetFunctionPointerForDelegate(_thumbProc);
    wc.hInstance = GetModuleHandle(null);
    wc.hbrBackground = IntPtr.Zero;
    wc.lpszClassName = "PixiAppViewport";
    RegisterClassEx(ref wc);
  }

  static bool UpdateThumbProps(IntPtr id, int w, int h, int sw, int sh) {
    DWM_THUMBNAIL_PROPERTIES p = new DWM_THUMBNAIL_PROPERTIES();
    p.dwFlags = 0x1 | 0x2 | 0x4 | 0x8 | 0x10;
    p.rcDestination.Left = 0;
    p.rcDestination.Top = 0;
    p.rcDestination.Right = w;
    p.rcDestination.Bottom = h;
    p.rcSource.Left = 0;
    p.rcSource.Top = 0;
    p.rcSource.Right = sw;
    p.rcSource.Bottom = sh;
    p.opacity = 255;
    p.fVisible = true;
    p.fSourceClientAreaOnly = true;
    return DwmUpdateThumbnailProperties(id, ref p) == 0;
  }

  public static void DestroyThumb() {
    _thumbDesktop = false;
    _deskFailCount = 0;
    _deskIntervalTicks = _deskTargetInterval;
    _lastDeskRender = 0;
    try { ReleaseDesktopBuffers(); } catch {}
    if (_thumbId != IntPtr.Zero) {
      try { DwmUnregisterThumbnail(_thumbId); } catch {}
      _thumbId = IntPtr.Zero;
    }
    IntPtr mag = _magChild; _magChild = IntPtr.Zero;
    IntPtr host = _thumbHost; _thumbHost = IntPtr.Zero;
    // Destroy host first (child magnifier goes with it), then clear any leftovers.
    if (host != IntPtr.Zero) {
      try { if (IsWindow(host)) DestroyWindow(host); } catch {}
    }
    if (mag != IntPtr.Zero) {
      try { if (IsWindow(mag)) DestroyWindow(mag); } catch {}
    }
    IntPtr parent = _thumbParent; _thumbParent = IntPtr.Zero;
    if (parent != IntPtr.Zero) {
      try { SetWindowDisplayAffinity(parent, 0); } catch {}
    }
    _thumbSrc = IntPtr.Zero;
    _thumbFocus = IntPtr.Zero;
    _thumbW = 1;
    _thumbH = 1;
    _deskX = 0; _deskY = 0; _deskW = 1; _deskH = 1;
  }

  // Place the real app window directly behind the Electron window: bring it
  // above the parent first, then move the parent back on top of it.
  static void PlaceSourceBehind(IntPtr child, IntPtr parent, int x, int y, int w, int h) {
    SetWindowPos(child, parent, x, y, w, h, 0x0010 | 0x0020);
    SetWindowPos(parent, child, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010);
  }

  public static IntPtr Thumbnail(IntPtr child, IntPtr parent, int x, int y, int w, int h, double scale, out long origStyle, out long origEx) {
    origStyle = 0;
    origEx = 0;
    if (!IsWindow(child) || !IsWindow(parent) || w <= 0 || h <= 0) return IntPtr.Zero;
    if (scale <= 0.05 || scale > 1.0) scale = 0.75;
    DestroyThumb();
    RECT pr;
    GetWindowRect(parent, out pr);
    int pw = Math.Max(1, pr.Right - pr.Left);
    int ph = Math.Max(1, pr.Bottom - pr.Top);
    int sw = (int)Math.Round(w / scale);
    int sh = (int)Math.Round(h / scale);
    if (sw < 1) sw = 1;
    if (sh < 1) sh = 1;
    if (sw > pw) sw = pw;
    if (sh > ph) sh = ph;
    origStyle = GetWindowLongPtr(child, -16).ToInt64();
    origEx = GetWindowLongPtr(child, -20).ToInt64();
    if (IsIconic(child)) ShowWindow(child, 9);
    // Borderless top-level window kept directly behind the Electron window so
    // DWM can render a live, scaled thumbnail of it inside the app box.
    long style = 0x96000000L; // WS_POPUP | WS_VISIBLE | WS_CLIPSIBLINGS | WS_CLIPCHILDREN
    SetWindowLongPtr(child, -16, new IntPtr(style));
    long ex = (origEx & ~0x00040000L & ~0x00000100L) | 0x00000080L; // tool window, borderless
    SetWindowLongPtr(child, -20, new IntPtr(ex));
    PlaceSourceBehind(child, parent, pr.Left + 8, pr.Top + 8, sw, sh);
    ShowWindow(child, 4); // SW_SHOWNOACTIVATE
    EnsureThumbClass();
    POINT origin;
    origin.X = 0;
    origin.Y = 0;
    ClientToScreen(parent, ref origin);
    // DWM thumbnails require a top-level destination window, so use a
    // borderless tool popup owned by the Electron window and positioned over
    // the app box. Ownership keeps it above PIXI and out of the taskbar.
    IntPtr host = CreateWindowEx(0x00000080U, "PixiAppViewport", "", 0x80000000U, origin.X + x, origin.Y + y, w, h, parent, IntPtr.Zero, GetModuleHandle(null), IntPtr.Zero);
    if (host == IntPtr.Zero) {
      SetWindowLongPtr(child, -16, new IntPtr(origStyle));
      SetWindowLongPtr(child, -20, new IntPtr(origEx));
      return IntPtr.Zero;
    }
    _thumbHost = host;
    _thumbSrc = child;
    _thumbW = sw;
    _thumbH = sh;
    IntPtr id;
    int hr = DwmRegisterThumbnail(host, child, out id);
    if (hr != 0) {
      DestroyThumb();
      SetWindowLongPtr(child, -16, new IntPtr(origStyle));
      SetWindowLongPtr(child, -20, new IntPtr(origEx));
      return IntPtr.Zero;
    }
    _thumbId = id;
    UpdateThumbProps(id, w, h, sw, sh);
    ShowWindow(host, 4); // SW_SHOWNOACTIVATE
    try { SetFocus(host); } catch {}
    return host;
  }

  public static bool LayoutThumb(IntPtr source, IntPtr host, IntPtr parent, int x, int y, int w, int h, bool visible, double scale) {
    if (!IsWindow(source) || !IsWindow(host) || !IsWindow(parent)) return false;
    if (!visible || w <= 0 || h <= 0) {
      ShowWindow(host, 0);
      ShowWindow(source, 0);
      return true;
    }
    if (scale <= 0.05 || scale > 1.0) scale = 0.75;
    RECT pr;
    GetWindowRect(parent, out pr);
    int pw = Math.Max(1, pr.Right - pr.Left);
    int ph = Math.Max(1, pr.Bottom - pr.Top);
    int sw = (int)Math.Round(w / scale);
    int sh = (int)Math.Round(h / scale);
    if (sw < 1) sw = 1;
    if (sh < 1) sh = 1;
    if (sw > pw) sw = pw;
    if (sh > ph) sh = ph;
    POINT origin;
    origin.X = 0;
    origin.Y = 0;
    ClientToScreen(parent, ref origin);
    // Move the owned thumbnail popup over the app box and keep the source
    // window behind PIXI at the larger virtual resolution.
    ShowWindow(source, 4);
    PlaceSourceBehind(source, parent, pr.Left + 8, pr.Top + 8, sw, sh);
    SetWindowPos(host, IntPtr.Zero, origin.X + x, origin.Y + y, w, h, 0x0010 | 0x0004 | 0x0020);
    ShowWindow(host, 4);
    _thumbHost = host;
    _thumbSrc = source;
    _thumbW = sw;
    _thumbH = sh;
    if (_thumbId != IntPtr.Zero) UpdateThumbProps(_thumbId, w, h, sw, sh);
    return true;
  }

  public static bool DetachThumbnail(IntPtr child, long origStyle, long origEx) {
    DestroyThumb();
    if (!IsWindow(child)) return false;
    SetWindowLongPtr(child, -16, new IntPtr(origStyle));
    SetWindowLongPtr(child, -20, new IntPtr(origEx));
    SetWindowPos(child, IntPtr.Zero, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0020);
    ShowWindow(child, 3);
    SetForegroundWindow(child);
    BringWindowToTop(child);
    return true;
  }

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

  public static IntPtr DesktopThumbnail(IntPtr parent, int x, int y, int w, int h) {
    if (!IsWindow(parent) || w <= 0 || h <= 0) return IntPtr.Zero;
    DestroyThumb();

    int[] mon = GetSecondaryMonitorBounds();
    int vx = mon[0];
    int vy = mon[1];
    int vw = Math.Max(1, mon[2] - mon[0]);
    int vh = Math.Max(1, mon[3] - mon[1]);

    EnsureThumbClass();
    POINT origin; origin.X = 0; origin.Y = 0;
    ClientToScreen(parent, ref origin);
    // View-only GDI mirror of the second (NOCA) monitor with live cursor.
    IntPtr host = CreateWindowEx(0x00000080U, "PixiAppViewport", "", 0x80000000U, origin.X + x, origin.Y + y, w, h, parent, IntPtr.Zero, GetModuleHandle(null), IntPtr.Zero);
    if (host == IntPtr.Zero) return IntPtr.Zero;

    _thumbHost = host;
    _magChild = IntPtr.Zero;
    _thumbSrc = GetDesktopWindow();
    _thumbW = vw; _thumbH = vh;
    _thumbDesktop = true;
    _deskX = vx; _deskY = vy; _deskW = vw; _deskH = vh;
    _thumbParent = parent;
    _thumbId = IntPtr.Zero;
    _lastDeskRender = 0;
    _deskIntervalTicks = _deskTargetInterval;
    _deskFailCount = 0;

    ShowWindow(host, 4);
    try { RenderDesktopThumb(); } catch {}
    _lastDeskRender = DateTime.Now.Ticks;
    return host;
  }

  public static bool LayoutDesktopThumb(IntPtr host, IntPtr parent, int x, int y, int w, int h, bool visible) {
    if (!IsWindow(host) || !IsWindow(parent)) return false;
    if (!visible || w <= 0 || h <= 0) {
      ShowWindow(host, 0);
      return true;
    }
    int[] mon = GetSecondaryMonitorBounds();
    int vx = mon[0];
    int vy = mon[1];
    int vw = Math.Max(1, mon[2] - mon[0]);
    int vh = Math.Max(1, mon[3] - mon[1]);
    _deskX = vx; _deskY = vy; _deskW = vw; _deskH = vh;
    _thumbW = vw; _thumbH = vh;
    POINT origin; origin.X = 0; origin.Y = 0;
    ClientToScreen(parent, ref origin);
    SetWindowPos(host, IntPtr.Zero, origin.X + x, origin.Y + y, w, h, 0x0010 | 0x0004 | 0x0020);
    ShowWindow(host, 4);
    try { RenderDesktopThumb(); } catch {}
    return true;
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

  // "Desktop mode": cut a rectangular hole through the PIXI window so the
  // real desktop shows through and receives input, making the box an AR
  // spatial workspace. The region is the window client area minus the box.
  public static void ApplyDesktopHole(IntPtr parent, int x, int y, int w, int h) {
    if (!IsWindow(parent) || w <= 0 || h <= 0) { ClearDesktopHole(parent); return; }
    RECT rc;
    GetClientRect(parent, out rc);
    int pw = Math.Max(1, rc.Right - rc.Left);
    int ph = Math.Max(1, rc.Bottom - rc.Top);
    int x1 = Math.Max(0, Math.Min(pw, x));
    int y1 = Math.Max(0, Math.Min(ph, y));
    int x2 = Math.Max(0, Math.Min(pw, x + w));
    int y2 = Math.Max(0, Math.Min(ph, y + h));
    IntPtr full = CreateRectRgn(0, 0, pw, ph);
    IntPtr hole = CreateRectRgn(x1, y1, x2, y2);
    IntPtr rgn = CreateRectRgn(0, 0, 0, 0);
    CombineRgn(rgn, full, hole, 4); // RGN_DIFF
    SetWindowRgn(parent, rgn, true); // window owns rgn on success
    DeleteObject(full);
    DeleteObject(hole);
  }
  public static void ClearDesktopHole(IntPtr parent) {
    if (!IsWindow(parent)) return;
    SetWindowRgn(parent, IntPtr.Zero, true);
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
      $secMon = [PixiEmbed]::GetSecondaryMonitorBounds()
      $hasSec = ($secMon[4] -eq 1)
      foreach ($h in [PixiEmbed]::TopWindows()) {
        $r = [PixiEmbed]::RectOf($h)
        $area = [int64]($r[2] - $r[0]) * [int64]($r[3] - $r[1])
        if ($area -lt 20000) { continue }
        # Never steal a pre-existing window from Monitor 1 when Monitor 2 is active.
        if ($hasSec -and $Before.ContainsKey($h.ToInt64())) {
          $cx = [int](($r[0] + $r[2]) / 2)
          $cy = [int](($r[1] + $r[3]) / 2)
          $onSec = ($cx -ge $secMon[0] -and $cx -lt $secMon[2] -and $cy -ge $secMon[1] -and $cy -lt $secMon[3])
          if (-not $onSec) { continue }
        }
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
  if ($e.mode -eq 'desktop' -or $e.mode -eq 'desktop_app') {
    try { [PixiEmbed]::DestroyThumb() } catch {}
    return @{ ok = $true }
  }
  if ($e.mode -eq 'thumbnail') { try { [PixiEmbed]::DestroyThumb() } catch {} }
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
    mode = 'embedded'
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

  if ($script:embedded -and $script:embedded.mode -notin @('desktop', 'desktop_app')) { Close-Embedded | Out-Null }

  # Second-desktop mode: Electron mirrors Monitor 2 natively via hardware-accelerated
  # desktopCapturer (<video>) — no cross-process Win32 popup window needed.
  if ($launch -eq 'desktop' -or $appId -eq '__desktop__') {
    $mon = [PixiEmbed]::GetSecondaryMonitorBounds()
    $script:embedded = @{
      mode = 'desktop'
      parent = $parent.ToInt64()
      name = $(if ($name) { $name } else { 'Second Desktop (NOCA)' })
      hwnd = 0
      hostHwnd = 0
      windowPid = 0
      launchedPid = 0
      origStyle = [int64]0
      origEx = [int64]0
      embedded = $true
      matchExe = ''
      x = $x; y = $y; width = $w; height = $h
    }
    return @{ ok = $true; hwnd = 0; pid = 0; title = 'Second Desktop (NOCA)'; desktop = $true; secondary = ($mon[4] -eq 1) }
  }

  $before = @{}
  foreach ($wh in [PixiEmbed]::TopWindows()) { $before[$wh.ToInt64()] = $true }

  $launchedPid = 0
  # Resolve exe + new-window flags for browsers and multi-window apps so launching
  # them opens a SEPARATE window on Monitor 2 instead of focusing Monitor 1's window.
  $newWinExe = ''
  $newWinArgs = @()
  $hintText = ("$exe $matchExe $name $appId").ToLowerInvariant()
  if ($hintText -match 'chrome\.exe|google chrome|\bchrome\b') {
    $cands = @($exe, $matchExe, "$env:ProgramFiles\Google\Chrome\Application\chrome.exe", "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe", "$env:LocalAppData\Google\Chrome\Application\chrome.exe")
    foreach ($c in $cands) { if ($c -and (Test-Path -LiteralPath $c)) { $newWinExe = $c; $newWinArgs = @('--new-window', 'about:blank'); break } }
  } elseif ($hintText -match 'msedge\.exe|microsoft edge|\bedge\b') {
    $cands = @($exe, $matchExe, "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe", "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe")
    foreach ($c in $cands) { if ($c -and (Test-Path -LiteralPath $c)) { $newWinExe = $c; $newWinArgs = @('--new-window', 'about:blank'); break } }
  } elseif ($hintText -match 'brave\.exe|\bbrave\b') {
    $cands = @($exe, $matchExe, "$env:ProgramFiles\BraveSoftware\Brave-Browser\Application\brave.exe", "$env:LocalAppData\BraveSoftware\Brave-Browser\Application\brave.exe")
    foreach ($c in $cands) { if ($c -and (Test-Path -LiteralPath $c)) { $newWinExe = $c; $newWinArgs = @('--new-window', 'about:blank'); break } }
  } elseif ($hintText -match 'firefox\.exe|\bfirefox\b') {
    $cands = @($exe, $matchExe, "$env:ProgramFiles\Mozilla Firefox\firefox.exe", "${env:ProgramFiles(x86)}\Mozilla Firefox\firefox.exe")
    foreach ($c in $cands) { if ($c -and (Test-Path -LiteralPath $c)) { $newWinExe = $c; $newWinArgs = @('-new-window', 'about:blank'); break } }
  } elseif ($hintText -match 'code\.exe|visual studio code') {
    $cands = @($exe, $matchExe, "$env:LocalAppData\Programs\Microsoft VS Code\Code.exe", "$env:ProgramFiles\Microsoft VS Code\Code.exe")
    foreach ($c in $cands) { if ($c -and (Test-Path -LiteralPath $c)) { $newWinExe = $c; $newWinArgs = @('--new-window'); break } }
  }

  if ($newWinExe) {
    try {
      $wd = Split-Path -Path $newWinExe -Parent
      $proc = Start-Process -FilePath $newWinExe -ArgumentList $newWinArgs -WorkingDirectory $wd -PassThru -ErrorAction Stop
      if ($proc) { $launchedPid = [int]$proc.Id }
      if (-not $matchExe) { $matchExe = $newWinExe }
    } catch {
      return @{ ok = $false; error = ("Could not start new window: " + $_.Exception.Message); standalone = $false }
    }
  } elseif ($launch -eq 'exe') {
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
  if ($hwnd -ne [IntPtr]::Zero) {
    # Always open the application full-window maximized on Monitor 2 so NOCA
    # can automate it cleanly while PIXI remains untouched on Monitor 1.
    $null = [PixiEmbed]::MoveAndMaximizeOnSecondMonitor($hwnd)
    $winPid = [int][PixiEmbed]::PidOf($hwnd)
    $title = [PixiEmbed]::Text($hwnd)
  } else {
    $winPid = $launchedPid
    $title = $(if ($name) { $name } else { 'Second Desktop (NOCA)' })
  }

  # Electron mirrors Monitor 2 natively via desktopCapturer (<video>) — no
  # cross-process Win32 popup window or GDI polling loop.
  $mon = [PixiEmbed]::GetSecondaryMonitorBounds()
  $script:embedded = @{
    hwnd = $(if ($hwnd -ne [IntPtr]::Zero) { $hwnd.ToInt64() } else { [int64]0 })
    windowPid = $winPid
    launchedPid = $launchedPid
    origStyle = [int64]0
    origEx = [int64]0
    embedded = $true
    mode = 'desktop_app'
    hostHwnd = 0
    matchExe = $matchExe
    name = $name
    parent = $parent.ToInt64()
    keepOpen = ($req.keepOpen -eq $true)
    x = $x; y = $y; width = $w; height = $h
  }
  return @{
    ok = $true
    hwnd = $(if ($hwnd -ne [IntPtr]::Zero) { $hwnd.ToInt64() } else { [int64]0 })
    pid = $winPid
    title = $title
    desktop = $true
    secondary = ($mon[4] -eq 1)
  }
}

function Invoke-PixiEmbedCommand($req) {
  switch ([string]$req.cmd) {
    'ping' { return @{ ok = $true } }
    'open' { return Open-App $req }
    'layout' {
      if (-not $script:embedded) { return @{ ok = $true; embedded = $false } }
      $x = [int]$req.x; $y = [int]$req.y; $w = [int]$req.width; $h = [int]$req.height
      $visible = $true
      if ($req.visible -ne $null -and -not [bool]$req.visible) { $visible = $false }
      if ($w -le 0 -or $h -le 0) { $visible = $false }
      if ($script:embedded.mode -eq 'desktop' -or $script:embedded.mode -eq 'desktop_app') {
        $script:embedded.x = $x; $script:embedded.y = $y; $script:embedded.width = $w; $script:embedded.height = $h
        return @{ ok = $true; embedded = $true; desktop = $true }
      }
      $eh = [IntPtr][long]$script:embedded.hwnd
      if (-not [PixiEmbed]::IsWindow($eh)) {
        # The embedded window closed itself (e.g. a splash screen or a modal
        # dialog that was answered). Adopt the real app window if it appeared.
        if ($script:embedded.mode -eq 'thumbnail') {
          try { [PixiEmbed]::DestroyThumb() } catch {}
          $script:embedded = $null
          return @{ ok = $true; embedded = $false }
        }
        if ($visible -and (Recover-Embedded -x $x -y $y -w $w -h $h)) {
          return @{ ok = $true; embedded = $true }
        }
        $script:embedded = $null
        return @{ ok = $true; embedded = $false }
      }
      $alpha = 255
      if ($req.alpha -ne $null) { try { $alpha = [int]$req.alpha } catch { $alpha = 255 } }
      if ($script:embedded.mode -eq 'thumbnail') {
        $hostHwnd = [IntPtr][long]$script:embedded.hostHwnd
        $parentHwnd = [IntPtr][long]$script:embedded.parent
        $scale = [double]$script:embedded.scale
        $null = [PixiEmbed]::LayoutThumb($eh, $hostHwnd, $parentHwnd, $x, $y, $w, $h, $visible, $scale)
        return @{ ok = $true; embedded = $true }
      }
      $null = [PixiEmbed]::Layout($eh, $x, $y, $w, $h, $visible, $alpha)
      return @{ ok = $true; embedded = $true }
    }
    'maximize' {
      if (-not $script:embedded) { return @{ ok = $false; error = 'No embedded application.' } }
      $e = $script:embedded
      $script:embedded = $null
      if ($e.mode -eq 'desktop' -or $e.mode -eq 'desktop_app') {
        try { [PixiEmbed]::DestroyThumb() } catch {}
        return @{ ok = $true; desktop = $true }
      }
      $eh = [IntPtr][long]$e.hwnd
      if (-not [PixiEmbed]::IsWindow($eh)) { return @{ ok = $false; error = 'Application window is no longer available.' } }
      if ($e.mode -eq 'thumbnail') {
        $done = [PixiEmbed]::DetachThumbnail($eh, [int64]$e.origStyle, [int64]$e.origEx)
        if (-not $done) { return @{ ok = $false; error = 'Could not open application window.' } }
        return @{ ok = $true }
      }
      $done = [PixiEmbed]::DetachMaximize($eh, [int64]$e.origStyle, [int64]$e.origEx)
      if (-not $done) { return @{ ok = $false; error = 'Could not open application window.' } }
      return @{ ok = $true }
    }
    'close' { return Close-Embedded }
    'bounds' {
      if ($script:embedded -and ($script:embedded.mode -eq 'desktop' -or $script:embedded.mode -eq 'desktop_app')) {
        $mon = [PixiEmbed]::GetSecondaryMonitorBounds()
        return @{
          ok = $true
          x = $mon[0]
          y = $mon[1]
          width = [Math]::Max(1, $mon[2] - $mon[0])
          height = [Math]::Max(1, $mon[3] - $mon[1])
          hwnd = [int64]$script:embedded.hwnd
          pid = [int]$script:embedded.windowPid
          desktop = $true
          secondary = ($mon[4] -eq 1)
        }
      }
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
  $stdin = [Console]::In
  $readTask = $null
  while ($true) {
    if (-not $readTask) { $readTask = $stdin.ReadLineAsync() }
    # Wait for the next command without blocking the Win32 message queue:
    # the thumbnail host window runs on this thread, so its input/paint
    # messages must be dispatched while we idle between commands.
    $ready = $false
    $waitMs = if ($script:embedded) { 35 } else { 80 }
    try { $ready = $readTask.Wait($waitMs) } catch { break }
    if (-not $ready) {
      try { [PixiEmbed]::PumpMessages() } catch {}
      continue
    }
    $line = $null
    try { $line = $readTask.Result } catch { break }
    $readTask = $null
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
    try { [PixiEmbed]::PumpMessages() } catch {}
  }
  # Electron closed its end of stdin: clean up any embedded application unless keepOpen was requested.
  if ($script:embedded -and -not $script:embedded.keepOpen) { Close-Embedded | Out-Null }
}
