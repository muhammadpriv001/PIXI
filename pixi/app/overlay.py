"""Native Windows overlay for PIXI's Freefall PC control.

Draws, without stealing focus or blocking clicks, a slowly breathing dark-teal
border around the whole controlled screen and a Freefall-style "Drop" cursor
slightly larger than the real cursor that tracks the pointer.

The overlay is a layered Win32 popup window updated with UpdateLayeredWindow
(per-pixel premultiplied alpha).  It polls PIXI's /api/control/state endpoint
and shows only while Freefall is actively controlling the PC.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import sys
import time
import urllib.request
from ctypes import wintypes

# Pillow + numpy are in PIXI's virtualenv.
from PIL import Image, ImageDraw, ImageFont
import numpy as np

# --------------------------------------------------------------------------- #
# Win32 setup
# --------------------------------------------------------------------------- #
user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WS_POPUP = 0x80000000
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
GWL_EXSTYLE = -20
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
HWND_TOPMOST = -1
ULW_ALPHA = 2
AC_SRC_OVER = 0
AC_SRC_ALPHA = 1
BI_RGB = 0
DIB_RGB_COLORS = 0
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
WDA_EXCLUDEFROMCAPTURE = 0x00000011

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


def _ensure_dpi_aware() -> None:
    try:
        fn = getattr(user32, "SetProcessDpiAwarenessContext", None)
        if fn:
            fn(ctypes.c_void_p(-4))
            return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_byte),
        ("BlendFlags", ctypes.c_byte),
        ("SourceConstantAlpha", ctypes.c_byte),
        ("AlphaFormat", ctypes.c_byte),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class SIZE(ctypes.Structure):
    _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]


user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassW.argtypes = [ctypes.c_void_p]
user32.RegisterClassW.restype = wintypes.ATOM
user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
user32.CreateWindowExW.restype = wintypes.HWND
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = wintypes.BOOL
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.SetWindowPos.restype = wintypes.BOOL
user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
user32.GetCursorPos.restype = wintypes.BOOL
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateMutexW.restype = wintypes.HANDLE
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
                                   ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wintypes.HDC]
user32.UpdateLayeredWindow.argtypes = [
    wintypes.HWND, wintypes.HDC, ctypes.POINTER(POINT), ctypes.POINTER(SIZE),
    wintypes.HDC, ctypes.POINTER(POINT), wintypes.COLORREF, ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD,
]
user32.UpdateLayeredWindow.restype = wintypes.BOOL


# --------------------------------------------------------------------------- #
# Drawing helpers
# --------------------------------------------------------------------------- #
def _build_drop_sprite(px_per_unit: float = 1.62, ss: int = 3) -> tuple[Image.Image, float, float]:
    """Render Freefall's Drop (28x28 box, circle r=9 at (16,16), tip at (3,3)).

    Returns (sprite, tip_x, tip_y) in sprite pixels.  The sprite includes a
    soft glow and is rendered supersampled then downsampled.
    """
    u = px_per_unit * ss
    pad_units = 6.0
    total_units = 28.0 + 2 * pad_units
    size_px = max(8, int(round(total_units * u)))
    s = u

    def p(x: float, y: float) -> tuple[float, float]:
        return ((x + pad_units) * s, (y + pad_units) * s)

    # Build the drop outline polygon.
    cx, cy = p(16, 16)
    r = 9.0 * s
    a0 = math.atan2(7.34 - 16, 18.43 - 16)
    a1 = math.atan2(18.43 - 16, 7.34 - 16)
    pts: list[tuple[float, float]] = [p(3, 3), p(18.43, 7.34)]
    steps = 72
    for i in range(1, steps):
        a = a0 + (a1 - a0) * i / steps
        pts.append((cx + math.cos(a) * r, cy + math.sin(a) * r))
    pts.append(p(7.34, 18.43))

    mask = Image.new("L", (size_px, size_px), 0)
    md = ImageDraw.Draw(mask)
    md.polygon(pts, fill=255)

    # Vertical/diagonal dark-teal gradient across the Drop (PIXI brand tones).
    grad = Image.new("RGBA", (size_px, size_px), (0, 0, 0, 0))
    gp = grad.load()
    # Bounding box of the drop in pixels
    x_min = int(min(x for x, _ in pts))
    x_max = int(max(x for x, _ in pts)) + 1
    y_min = int(min(y for _, y in pts))
    y_max = int(max(y for _, y in pts)) + 1
    x_min = max(0, x_min); y_min = max(0, y_min)
    x_max = min(size_px, x_max); y_max = min(size_px, y_max)
    c_top = (94, 200, 198)   # light teal
    c_mid = (15, 118, 119)   # PIXI teal
    c_bot = (12, 80, 82)     # deep teal
    span = max(1, x_max - x_min + y_max - y_min)
    for yy in range(y_min, y_max):
        for xx in range(x_min, x_max):
            t = ((xx - x_min) + (yy - y_min)) / span
            if t < 0.55:
                k = t / 0.55
                col = tuple(int(c_top[i] + (c_mid[i] - c_top[i]) * k) for i in range(3))
            else:
                k = (t - 0.55) / 0.45
                col = tuple(int(c_mid[i] + (c_bot[i] - c_mid[i]) * k) for i in range(3))
            gp[xx, yy] = (col[0], col[1], col[2], 255)
    body = Image.new("RGBA", (size_px, size_px), (0, 0, 0, 0))
    body.paste(grad, (0, 0), mask)

    # Soft dark-teal glow under the body.
    glow_mask = mask.filter(ImageFilter.GaussianBlur(radius=4.2 * ss))
    glow = Image.new("RGBA", (size_px, size_px), (15, 118, 119, 0))
    glow.putalpha(glow_mask.point(lambda v: int(v * 0.48)))
    canvas = Image.new("RGBA", (size_px, size_px), (0, 0, 0, 0))
    canvas.alpha_composite(glow)
    canvas.alpha_composite(body)

    # White highlight ellipse (9x6, rotated -45 deg) near (12.5, 12.5).
    hi_layer = Image.new("RGBA", (size_px, size_px), (0, 0, 0, 0))
    hd = ImageDraw.Draw(hi_layer)
    hx, hy = 12.5, 12.5
    rx, ry = 4.5, 3.0
    ang = math.radians(-45)
    ca, sa = math.cos(ang), math.sin(ang)
    hpts = []
    for i in range(48):
        t = 2 * math.pi * i / 48
        ex, ey = rx * math.cos(t), ry * math.sin(t)
        ux = hx + ex * ca - ey * sa
        uy = hy + ex * sa + ey * ca
        hpts.append(p(ux, uy))
    hd.polygon(hpts, fill=(255, 255, 255, 92))
    # Clip highlight to the Drop shape.
    hi_clip = Image.new("RGBA", (size_px, size_px), (0, 0, 0, 0))
    hi_clip.paste(hi_layer, (0, 0), mask)
    canvas.alpha_composite(hi_clip)

    # White outline, width 1.6 units.
    line = Image.new("RGBA", (size_px, size_px), (0, 0, 0, 0))
    ld = ImageDraw.Draw(line)
    lw = max(2, int(round(1.6 * s)))
    ld.line(pts + [pts[0]], fill=(255, 255, 255, 242), width=lw, joint="curve")
    canvas.alpha_composite(line)

    # Downsample to display resolution.
    target = max(8, int(round(total_units * px_per_unit)))
    sprite = canvas.resize((target, target), Image.LANCZOS)
    tip = (3.0 + pad_units) * px_per_unit
    return sprite, tip, tip


# Import ImageFilter late so the helper above stays readable.
from PIL import ImageFilter  # noqa: E402


def _premultiply_bgra(img: Image.Image) -> bytes:
    arr = np.asarray(img, dtype=np.uint16)
    a = arr[:, :, 3:4]
    rgb = (arr[:, :, :3] * a + 127) // 255
    out = np.empty((img.height, img.width, 4), dtype=np.uint8)
    out[:, :, 0] = rgb[:, :, 2]
    out[:, :, 1] = rgb[:, :, 1]
    out[:, :, 2] = rgb[:, :, 0]
    out[:, :, 3] = arr[:, :, 3]
    return out.tobytes()


class Overlay:
    def __init__(self, port: int) -> None:
        _ensure_dpi_aware()
        self.port = port
        self.x = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
        self.y = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
        self.w = max(1, user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
        self.h = max(1, user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
        self.hwnd = 0
        self.memdc = 0
        self.dib = 0
        self.bits = ctypes.c_void_p()
        self.visible = False
        self._msg = WNDPROC(self._wndproc)
        self._sprite, self._tip_base, _ = _build_drop_sprite()
        self._sprite_cache: dict[float, tuple[Image.Image, float, float]] = {}
        # Opensky-inspired pointer borrowing: remember where the user's hand
        # was so we can return the cursor there after acting.
        self._user_hand: tuple[int, int] | None = None
        # Numbered badges for targeting (opensky "numbers" feature).
        self._badges: list[tuple[int, int, int]] = []  # (x, y, number)
        self._create_window()
        self._create_surface()

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == 0x0083:  # WM_NCCALCSIZE
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _create_window(self) -> None:
        hinst = kernel32.GetModuleHandleW(None)
        cls_name = f"PixiControlOverlay{os.getpid()}"
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._msg
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        user32.RegisterClassW(ctypes.byref(wc))
        ex = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        self.hwnd = user32.CreateWindowExW(
            ex, cls_name, "PIXI Control Overlay", WS_POPUP,
            self.x, self.y, self.w, self.h, None, None, hinst, None,
        )
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        # Exclude the helper overlay from screen capture when Windows supports
        # it, so Freefall's planner still sees the real apps without artifacts.
        try:
            user32.SetWindowDisplayAffinity(self.hwnd, WDA_EXCLUDEFROMCAPTURE)
        except Exception:
            pass

    def _create_surface(self) -> None:
        self.screen_dc = user32.GetDC(None)
        self.memdc = gdi32.CreateCompatibleDC(self.screen_dc)
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = self.w
        bmi.bmiHeader.biHeight = -self.h  # top-down
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        self.dib = gdi32.CreateDIBSection(self.memdc, ctypes.byref(bmi), DIB_RGB_COLORS,
                                          ctypes.byref(self.bits), None, 0)
        if not self.dib:
            raise ctypes.WinError(ctypes.get_last_error())
        gdi32.SelectObject(self.memdc, self.dib)
        self._pt_dst = POINT(self.x, self.y)
        self._pt_src = POINT(0, 0)
        self._size = SIZE(self.w, self.h)
        self._blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)

    def show(self, on: bool) -> None:
        if on == self.visible:
            return
        self.visible = on
        if on:
            user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
            user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW)
        else:
            user32.ShowWindow(self.hwnd, SW_HIDE)

    def _sprite_for(self, scale: float) -> tuple[Image.Image, float, float]:
        key = round(scale, 3)
        cached = self._sprite_cache.get(key)
        if cached:
            return cached
        if abs(scale - 1.0) < 0.002:
            out = (self._sprite, self._tip_base, self._tip_base)
        else:
            w = max(4, int(round(self._sprite.width * scale)))
            h = max(4, int(round(self._sprite.height * scale)))
            out = (self._sprite.resize((w, h), Image.BILINEAR),
                   self._tip_base * scale, self._tip_base * scale)
        if len(self._sprite_cache) > 12:
            self._sprite_cache.clear()
        self._sprite_cache[key] = out
        return out

    def _cursor_pos(self) -> tuple[int, int]:
        pt = POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        return pt.x - self.x, pt.y - self.y

    # ------------------------------------------------------------------ #
    # Opensky-inspired pointer borrowing
    # ------------------------------------------------------------------ #
    def note_user_hand(self) -> tuple[int, int] | None:
        """Record where the user's hand (cursor) is right now, before PIXI
        acts.  Returns the position so the caller can restore it later."""
        self._user_hand = self._cursor_pos()
        return self._user_hand

    def return_cursor_to_user(self) -> None:
        """Move the cursor back to where the user's hand was when PIXI
        started acting (opensky "borrow the pointer" pattern)."""
        if self._user_hand is None:
            return
        try:
            # SetCursorPos works in screen coordinates (absolute virtual screen).
            user32.SetCursorPos(self.x + self._user_hand[0], self.y + self._user_hand[1])
        except Exception:
            pass

    # ------------------------------------------------------------------ #
    # Numbered badges (opensky "numbers" targeting feature)
    # ------------------------------------------------------------------ #
    def set_badges(self, badges: list[tuple[int, int, int]]) -> None:
        """Set numbered targeting badges: [(x, y, number), ...]."""
        self._badges = badges

    def clear_badges(self) -> None:
        self._badges = []

    # ------------------------------------------------------------------ #
    # Unseen capture (opensky "Unseen" feature)
    # ------------------------------------------------------------------ #
    def hide(self) -> None:
        """Hide the overlay so it doesn't appear in screen captures."""
        try:
            user32.ShowWindow(self.hwnd, SW_HIDE)
            self.visible = False
        except Exception:
            pass

    def show(self, on: bool) -> None:
        if on == self.visible:
            return
        self.visible = on
        if on:
            user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
            user32.SetWindowPos(self.hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW)
        else:
            user32.ShowWindow(self.hwnd, SW_HIDE)

    def render(self, t: float) -> None:
        w, h = self.w, self.h
        frame = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(frame, "RGBA")
        # Slow breathing (~4.8 s period), 0..1.
        breath = 0.5 - 0.5 * math.cos(2.0 * math.pi * t / 4.8)
        # Outer glow + inner line, matching the Freefall Drop cursor (PIXI dark teal).
        # Breathing border is fully transparent background so it never darkens or
        # blacks out the controlled screen; it is also excluded from capture.
        inset = 7
        radius = max(10, min(34, h // 28))
        box = [inset, inset, w - 1 - inset, h - 1 - inset]
        ga = int(20 + 30 * breath)
        la = int(150 + 100 * breath)
        c_top = (94, 200, 198)   # light teal
        c_mid = (15, 118, 119)   # PIXI teal
        c_bot = (12, 80, 82)     # deep teal
        def lerpc(a, b, k):
            return tuple(int(a[i] + (b[i] - a[i]) * k) for i in range(3))
        # Vertical gradient alpha so the border matches the Drop's glow.
        d.rounded_rectangle(box, radius=radius, outline=lerpc(c_top, c_mid, breath) + (ga,), width=22)
        d.rounded_rectangle(box, radius=radius, outline=lerpc(c_mid, c_bot, breath) + (int(ga * 1.25),), width=13)
        d.rounded_rectangle(box, radius=radius, outline=c_bot + (int(70 + 60 * breath),), width=8)
        d.rounded_rectangle(box, radius=radius, outline=(15, 118, 119, la), width=5)
        # Subtle inner highlight line.
        box2 = [inset + 4, inset + 4, w - 1 - inset - 4, h - 1 - inset - 4]
        d.rounded_rectangle(box2, radius=max(6, radius - 4), outline=(94, 200, 198, int(30 + 45 * breath)), width=1)

        # Freefall-style Drop cursor: slightly larger than the real cursor,
        # tip anchored exactly at the pointer, breathing like the companion.
        cx, cy = self._cursor_pos()
        scale = 1.0 + 0.035 * breath
        sprite, tip_x, tip_y = self._sprite_for(scale)
        px = int(round(cx - tip_x))
        py = int(round(cy - tip_y - 1.5 * breath))
        frame.alpha_composite(sprite, (px, py)) if (0 <= px <= w - sprite.width and 0 <= py <= h - sprite.height) else self._paste_clipped(frame, sprite, px, py)

        # Numbered badges (opensky "numbers" targeting feature).
        if self._badges:
            bd = ImageDraw.Draw(frame, "RGBA")
            badge_font_size = max(10, min(24, h // 40))
            try:
                bfont = ImageFont.truetype("segoeuib.ttf", badge_font_size)
            except Exception:
                bfont = ImageFont.load_default()
            for bx, by, num in self._badges:
                r = 14
                # badge circle
                bd.ellipse([bx - r, by - r, bx + r, by + r], fill=(15, 118, 119, 235))
                # number text
                tb = bd.textbbox((0, 0), str(num), font=bfont)
                tw = tb[2] - tb[0]
                th = tb[3] - tb[1]
                bd.text((bx - tw // 2, by - th // 2), str(num), fill=(255, 255, 255, 255), font=bfont)

        data = _premultiply_bgra(frame)
        ctypes.memmove(self.bits, data, len(data))
        ok = user32.UpdateLayeredWindow(
            self.hwnd, self.screen_dc, ctypes.byref(self._pt_dst), ctypes.byref(self._size),
            self.memdc, ctypes.byref(self._pt_src), 0, ctypes.byref(self._blend), ULW_ALPHA,
        )
        if not ok:
            # Transient failure is not fatal; next frame retries.
            pass

    @staticmethod
    def _paste_clipped(frame: Image.Image, sprite: Image.Image, x: int, y: int) -> None:
        sx = max(0, -x)
        sy = max(0, -y)
        dx = max(0, x)
        dy = max(0, y)
        cw = min(sprite.width - sx, frame.width - dx)
        ch = min(sprite.height - sy, frame.height - dy)
        if cw > 0 and ch > 0:
            frame.alpha_composite(sprite.crop((sx, sy, sx + cw, sy + ch)), (dx, dy))


def _poll_state(port: int) -> dict:
    url = f"http://127.0.0.1:{port}/api/control/state"
    try:
        with urllib.request.urlopen(url, timeout=0.5) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return {}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()

    # Single instance across PIXI restarts.
    if sys.platform == "win32":
        mutex = kernel32.CreateMutexW(None, True, "Local\\PixiControlOverlaySingleton")
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            return 0
    overlay = Overlay(args.port)
    active = False
    next_poll = 0.0
    last_frame = 0.0
    start = time.time()
    try:
        while True:
            now = time.time()
            if now >= next_poll:
                st = _poll_state(args.port)
                new_active = bool(st.get("active"))
                if new_active != active:
                    active = new_active
                    overlay.show(active)
                    last_frame = 0.0
                next_poll = now + (0.15 if active else 0.35)
            if active and now - last_frame >= 1.0 / 24.0:
                overlay.render(now - start)
                last_frame = now
                time.sleep(0.004)
            else:
                time.sleep(0.008 if active else 0.05)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            overlay.show(False)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
