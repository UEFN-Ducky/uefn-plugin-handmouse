"""Eyes: capture a window or a monitor as a downscaled PNG, with no extra packages.

Windows does the work: PrintWindow draws one window even when it is covered, BitBlt reads a
monitor, StretchBlt (HALFTONE) downscales. The PNG is encoded with zlib. Pure helpers come
first so they test on any OS.
"""

from __future__ import annotations

import hashlib
import struct
import sys
import zlib

MAX_W = 1280


def fit_size(w: int, h: int, max_w: int = MAX_W) -> tuple[int, int, float]:
    """Target size no wider than max_w, and the factor to multiply image pixels by to get screen pixels."""
    if w <= 0 or h <= 0:
        raise ValueError("empty capture")
    if w <= max_w:
        return w, h, 1.0
    tw = max_w
    th = max(1, round(h * max_w / w))
    return tw, th, w / tw


def bgra_to_rgb(bgra: bytes) -> bytes:
    """32-bit BGRA rows (GDI order) to packed RGB, with C-speed slicing."""
    n = len(bgra) // 4
    rgb = bytearray(n * 3)
    rgb[0::3] = bgra[2::4]
    rgb[1::3] = bgra[1::4]
    rgb[2::3] = bgra[0::4]
    return bytes(rgb)


def png_bytes(rgb: bytes, w: int, h: int) -> bytes:
    """Packed RGB rows (top-down) as a PNG file."""
    stride = w * 3
    if len(rgb) != stride * h:
        raise ValueError("size mismatch")
    raw = b"".join(b"\x00" + rgb[y * stride:(y + 1) * stride] for y in range(h))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 3)) + chunk(b"IEND", b""))


def frame_hash(pixels: bytes) -> str:
    """Short fingerprint: equal hashes mean the picture did not change."""
    return hashlib.blake2b(pixels, digest_size=8).hexdigest()


# ---------- Windows ----------

def _win():
    """ctypes handles, loaded only on Windows and only when a capture runs."""
    import ctypes
    from ctypes import wintypes

    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    for fn in (gdi32.CreateCompatibleDC, gdi32.CreateCompatibleBitmap, gdi32.SelectObject, user32.GetDC,
               user32.GetForegroundWindow, user32.GetAncestor):
        fn.restype = ctypes.c_void_p
    gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
    gdi32.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
    gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
    gdi32.SetStretchBltMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
    gdi32.StretchBlt.argtypes = [ctypes.c_void_p] + [ctypes.c_int] * 4 + [ctypes.c_void_p] + [ctypes.c_int] * 4 + [wintypes.DWORD]
    gdi32.BitBlt.argtypes = [ctypes.c_void_p] + [ctypes.c_int] * 4 + [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
    gdi32.GetDIBits.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                                ctypes.c_void_p, wintypes.UINT]
    user32.GetDC.argtypes = [ctypes.c_void_p]
    user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.PrintWindow.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.RECT)]
    user32.GetAncestor.argtypes = [ctypes.c_void_p, wintypes.UINT]
    user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
    user32.IsIconic.argtypes = [ctypes.c_void_p]
    return ctypes, wintypes, user32, gdi32


class _DpiAware:
    """Per-monitor DPI awareness for this thread only, so rects are real pixels. The host keeps its own."""

    def __enter__(self):
        import ctypes
        self.old = None
        try:
            fn = ctypes.windll.user32.SetThreadDpiAwarenessContext
            fn.restype = ctypes.c_void_p
            fn.argtypes = [ctypes.c_void_p]
            self.old = fn(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
            self.fn = fn
        except (AttributeError, OSError):
            pass
        return self

    def __exit__(self, *exc):
        if self.old:
            self.fn(self.old)


def window_title(hwnd) -> str:
    ctypes, _, user32, _ = _win()
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def list_windows() -> list[dict]:
    """Visible, titled top-level windows, front to back."""
    ctypes, wintypes, user32, _ = _win()
    out: list[dict] = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, ctypes.c_void_p, ctypes.c_void_p)

    def each(hwnd, _):
        if user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
            title = window_title(hwnd)
            if title.strip():
                out.append({"hwnd": int(hwnd), "title": title})
        return True

    user32.EnumWindows(proc(each), None)
    return out


def find_window(target: str = "") -> tuple[int, str] | None:
    """'' or 'foreground' = the window in front; otherwise the first visible window whose title contains it."""
    _, _, user32, _ = _win()
    t = str(target or "").strip().lower()
    if t in ("", "foreground", "front"):
        hwnd = user32.GetAncestor(user32.GetForegroundWindow(), 2)  # GA_ROOT
        return (int(hwnd), window_title(hwnd)) if hwnd else None
    if t in ("uefn", "unreal"):
        t = "unreal editor"
    for w in list_windows():
        if t in w["title"].lower():
            return w["hwnd"], w["title"]
    return None


def window_rect(hwnd) -> tuple[int, int, int, int]:
    ctypes, wintypes, user32, _ = _win()
    r = wintypes.RECT()
    with _DpiAware():
        user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def capture(target: str = "", max_w: int = MAX_W) -> dict:
    """Capture a window ('' = the one in front, or part of its title) or 'screen' (the primary monitor)."""
    if sys.platform != "win32":
        return {"ok": False, "error": "Hand Mouse's agent sees the screen on Windows only."}
    ctypes, wintypes, user32, gdi32 = _win()
    screen = str(target or "").strip().lower() in ("screen", "monitor", "desktop")
    with _DpiAware():
        if screen:
            hwnd, title = 0, "Screen"
            x, y = 0, 0
            w, h = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
        else:
            found = find_window(target)
            if not found:
                return {"ok": False, "error": f"No visible window matches {target!r}.",
                        "windows": [w["title"] for w in list_windows()[:15]]}
            hwnd, title = found
            x, y, w, h = window_rect(hwnd)
        try:
            tw, th, scale = fit_size(w, h, max_w)
        except ValueError:
            return {"ok": False, "error": "That window has no size (minimized?)."}
        sdc = user32.GetDC(None)
        full_dc, small_dc = gdi32.CreateCompatibleDC(sdc), gdi32.CreateCompatibleDC(sdc)
        full_bmp, small_bmp = gdi32.CreateCompatibleBitmap(sdc, w, h), gdi32.CreateCompatibleBitmap(sdc, tw, th)
        try:
            old_full = gdi32.SelectObject(full_dc, full_bmp)
            if screen:
                gdi32.BitBlt(full_dc, 0, 0, w, h, sdc, 0, 0, 0x00CC0020)  # SRCCOPY
            elif not user32.PrintWindow(hwnd, full_dc, 2):  # PW_RENDERFULLCONTENT: also when covered
                gdi32.BitBlt(full_dc, 0, 0, w, h, sdc, x, y, 0x00CC0020)
            old_small = gdi32.SelectObject(small_dc, small_bmp)
            gdi32.SetStretchBltMode(small_dc, 4)  # HALFTONE
            gdi32.StretchBlt(small_dc, 0, 0, tw, th, full_dc, 0, 0, w, h, 0x00CC0020)
            gdi32.SelectObject(full_dc, old_full)
            gdi32.SelectObject(small_dc, old_small)  # GetDIBits needs the bitmap out of every DC

            class BMI(ctypes.Structure):
                _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                            ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                            ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                            ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wintypes.DWORD),
                            ("biClrImportant", wintypes.DWORD), ("pad", wintypes.DWORD * 4)]

            bmi = BMI(ctypes.sizeof(BMI) - 16, tw, -th, 1, 32, 0, 0, 0, 0, 0, 0)  # negative height: top-down
            buf = ctypes.create_string_buffer(tw * th * 4)
            if not gdi32.GetDIBits(small_dc, small_bmp, 0, th, buf, ctypes.byref(bmi), 0):
                return {"ok": False, "error": "Windows refused to read the captured pixels."}
            bgra = buf.raw
        finally:
            gdi32.DeleteObject(full_bmp)
            gdi32.DeleteObject(small_bmp)
            gdi32.DeleteDC(full_dc)
            gdi32.DeleteDC(small_dc)
            user32.ReleaseDC(None, sdc)
    rgb = bgra_to_rgb(bgra)
    return {"ok": True, "title": title, "hwnd": hwnd, "png": png_bytes(rgb, tw, th),
            "width": tw, "height": th, "scale": round(scale, 4), "origin": [x, y],
            "hash": frame_hash(rgb)}
