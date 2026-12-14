"""Desktop vision, screen overlay drawing, and confirmation-gated clicking for OpenJarvis.

Uses pure Win32 ctypes (DPI-aware multi-monitor GDI capture, cursor/mouse control),
DPI-aware PowerShell UIAutomationClient element lookup, dedicated Gemini Flash
``box_2d`` visual grounding, numpy downscaling/ruler rendering, and stdlib PNG encoding.
"""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wintypes
import json
import logging
import math
import os
import struct
import subprocess
import threading
import time
import zlib
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Win32 constants & structures
# ---------------------------------------------------------------------------

SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0
BI_RGB = 0
MONITORINFOF_PRIMARY = 0x00000001
SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

GA_ROOT = 2
SW_RESTORE = 9

INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _INPUT_UNION),
    ]


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", wintypes.DWORD),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


_MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL,
    wintypes.HMONITOR,
    wintypes.HDC,
    ctypes.POINTER(_RECT),
    wintypes.LPARAM,
)

_WNDENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL,
    wintypes.HWND,
    wintypes.LPARAM,
)

# Configure Win32 function prototypes
try:
    _user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    _user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
except AttributeError:
    pass

try:
    _user32.SetProcessDPIAware.argtypes = []
    _user32.SetProcessDPIAware.restype = wintypes.BOOL
except AttributeError:
    pass

_user32.EnumDisplayMonitors.argtypes = [
    wintypes.HDC,
    ctypes.POINTER(_RECT),
    _MONITORENUMPROC,
    wintypes.LPARAM,
]
_user32.EnumDisplayMonitors.restype = wintypes.BOOL

_user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
_user32.GetMonitorInfoW.restype = wintypes.BOOL

_user32.GetSystemMetrics.argtypes = [ctypes.c_int]
_user32.GetSystemMetrics.restype = ctypes.c_int

_user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
_user32.GetCursorPos.restype = wintypes.BOOL

_user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
_user32.SetCursorPos.restype = wintypes.BOOL

_user32.mouse_event.argtypes = [
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_size_t,
]
_user32.mouse_event.restype = None

_user32.GetDC.argtypes = [wintypes.HWND]
_user32.GetDC.restype = wintypes.HDC

_user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
_user32.ReleaseDC.restype = ctypes.c_int

_user32.GetForegroundWindow.argtypes = []
_user32.GetForegroundWindow.restype = wintypes.HWND

_user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_user32.GetWindowTextLengthW.restype = ctypes.c_int

_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowTextW.restype = ctypes.c_int

_user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetClassNameW.restype = ctypes.c_int

_user32.WindowFromPoint.argtypes = [wintypes.POINT]
_user32.WindowFromPoint.restype = wintypes.HWND

_user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
_user32.GetAncestor.restype = wintypes.HWND

_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
_user32.GetWindowRect.restype = wintypes.BOOL

_user32.SetForegroundWindow.argtypes = [wintypes.HWND]
_user32.SetForegroundWindow.restype = wintypes.BOOL

_user32.BringWindowToTop.argtypes = [wintypes.HWND]
_user32.BringWindowToTop.restype = wintypes.BOOL

_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD

_user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
_user32.AttachThreadInput.restype = wintypes.BOOL

_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.IsIconic.restype = wintypes.BOOL

_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.IsWindowVisible.restype = wintypes.BOOL

_user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
_user32.EnumWindows.restype = wintypes.BOOL

_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.ShowWindow.restype = wintypes.BOOL

_user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
_user32.SendInput.restype = wintypes.UINT

_kernel32.GetCurrentThreadId.argtypes = []
_kernel32.GetCurrentThreadId.restype = wintypes.DWORD

_gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
_gdi32.CreateCompatibleDC.restype = wintypes.HDC

_gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
_gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP

_gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
_gdi32.SelectObject.restype = wintypes.HGDIOBJ

_gdi32.BitBlt.argtypes = [
    wintypes.HDC,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HDC,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.DWORD,
]
_gdi32.BitBlt.restype = wintypes.BOOL

_gdi32.GetDIBits.argtypes = [
    wintypes.HDC,
    wintypes.HBITMAP,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.c_void_p,
    ctypes.POINTER(_BITMAPINFO),
    wintypes.UINT,
]
_gdi32.GetDIBits.restype = ctypes.c_int

_gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
_gdi32.DeleteObject.restype = wintypes.BOOL

_gdi32.DeleteDC.argtypes = [wintypes.HDC]
_gdi32.DeleteDC.restype = wintypes.BOOL


# ---------------------------------------------------------------------------
# DPI awareness & module capture state
# ---------------------------------------------------------------------------

_dpi_initialized = False
_dpi_lock = threading.Lock()

_capture_lock = threading.Lock()
_last_capture_png: Optional[bytes] = None
_last_capture_meta: Optional[Dict[str, Any]] = None

_circle_lock = threading.Lock()
_active_circle_rect: Optional[Dict[str, Any]] = None
_active_circle_png: Optional[bytes] = None


def ensure_dpi_aware() -> None:
    """Enable Per-Monitor DPI Awareness V2 (fallback to system DPI aware)."""
    global _dpi_initialized
    if _dpi_initialized:
        return
    with _dpi_lock:
        if _dpi_initialized:
            return
        try:
            ok = False
            if hasattr(_user32, "SetProcessDpiAwarenessContext"):
                ok = bool(
                    _user32.SetProcessDpiAwarenessContext(
                        DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
                    )
                )
            if not ok and hasattr(_user32, "SetProcessDPIAware"):
                _user32.SetProcessDPIAware()
        except Exception:
            pass
        _dpi_initialized = True


ensure_dpi_aware()


# ---------------------------------------------------------------------------
# Multi-monitor & active window helpers
# ---------------------------------------------------------------------------


def get_monitors() -> List[Dict[str, Any]]:
    """Enumerate all connected display monitors with physical DPI-aware coordinates."""
    ensure_dpi_aware()
    raw_monitors: List[Dict[str, Any]] = []

    def _callback(
        hmonitor: int,
        _hdc: int,
        _lprect: Any,
        _lparam: int,
    ) -> bool:
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if _user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
            r = info.rcMonitor
            width = max(1, int(r.right - r.left))
            height = max(1, int(r.bottom - r.top))
            raw_monitors.append(
                {
                    "left": int(r.left),
                    "top": int(r.top),
                    "width": width,
                    "height": height,
                    "primary": bool(info.dwFlags & MONITORINFOF_PRIMARY),
                }
            )
        return True

    cb = _MONITORENUMPROC(_callback)
    _user32.EnumDisplayMonitors(None, None, cb, 0)

    if not raw_monitors:
        w = max(1, int(_user32.GetSystemMetrics(SM_CXSCREEN) or 1920))
        h = max(1, int(_user32.GetSystemMetrics(SM_CYSCREEN) or 1080))
        raw_monitors.append(
            {"left": 0, "top": 0, "width": w, "height": h, "primary": True}
        )

    # Keep primary first, then left-to-right, top-to-bottom for stable indexing.
    raw_monitors.sort(key=lambda m: (not m["primary"], m["left"], m["top"]))
    monitors: List[Dict[str, Any]] = []
    for idx, mon in enumerate(raw_monitors):
        monitors.append({"index": idx, **mon})
    return monitors


def get_cursor_pos() -> Tuple[int, int]:
    """Return the current physical cursor position (x, y)."""
    ensure_dpi_aware()
    pt = wintypes.POINT()
    if _user32.GetCursorPos(ctypes.byref(pt)):
        return (int(pt.x), int(pt.y))
    return (0, 0)


def _get_window_title(hwnd: int) -> str:
    """Return the window title for a given HWND (empty string if none)."""
    if not hwnd:
        return ""
    try:
        length = _user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value.strip()
    except Exception:
        return ""


_TASKBAR_WINDOW_CLASSES = frozenset({"Shell_TrayWnd", "Shell_SecondaryTrayWnd"})


def _get_window_class(hwnd: int) -> str:
    """Return the Win32 window class name for a given HWND (empty string if none)."""
    if not hwnd:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(256)
        length = _user32.GetClassNameW(hwnd, buf, 256)
        if length <= 0:
            return ""
        return buf.value.strip()
    except Exception:
        return ""


def _is_jarvis_hud_title(title: str) -> bool:
    """Return True if the window title belongs to the OpenJarvis / J.A.R.V.I.S. HUD."""
    low = (title or "").strip().lower()
    return ("openjarvis" in low) or ("j.a.r.v.i.s" in low)


def _get_root_window_at_point(px: int, py: int) -> int:
    """Return the top-level root HWND under physical screen coordinates (px, py)."""
    try:
        pt = wintypes.POINT(int(px), int(py))
        hwnd = _user32.WindowFromPoint(pt)
        if not hwnd:
            return 0
        root = _user32.GetAncestor(hwnd, GA_ROOT)
        return int(root or hwnd)
    except Exception:
        return 0


def _monitor_containing_point(
    monitors: List[Dict[str, Any]], px: int, py: int
) -> Optional[Dict[str, Any]]:
    for m in monitors:
        if (
            m["left"] <= px < m["left"] + m["width"]
            and m["top"] <= py < m["top"] + m["height"]
        ):
            return dict(m)
    return None


def _pick_non_hud_monitor(
    monitors: List[Dict[str, Any]], hud_monitor_index: int
) -> Dict[str, Any]:
    """Choose a working monitor other than hud_monitor_index, preferring primary."""
    for m in monitors:
        if m["index"] != hud_monitor_index and m.get("primary"):
            return dict(m)
    for m in monitors:
        if m["index"] != hud_monitor_index:
            return dict(m)
    return dict(monitors[0])


def get_active_window_title() -> str:
    """Return the title of the current foreground window (empty string if none)."""
    try:
        hwnd = _user32.GetForegroundWindow()
        return _get_window_title(int(hwnd or 0))
    except Exception:
        return ""


def select_monitor(monitor: str = "cursor") -> Dict[str, Any]:
    """Resolve a monitor selector ('cursor'|'primary'|'secondary'|'last'|'<idx>').

    In 'cursor' mode on multi-monitor setups (>= 2 displays), if the window under
    the cursor OR the foreground window is the Jarvis HUD ('openjarvis' / 'j.a.r.v.i.s'),
    automatically selects the other working monitor (preferring primary when the HUD
    is on a secondary monitor) instead of capturing the Jarvis HUD itself.
    """
    sel = str(monitor or "cursor").strip().lower()

    if sel == "last":
        with _capture_lock:
            if _last_capture_meta is not None:
                return {
                    "index": int(_last_capture_meta.get("index", 0)),
                    "left": int(_last_capture_meta["left"]),
                    "top": int(_last_capture_meta["top"]),
                    "width": int(_last_capture_meta["width"]),
                    "height": int(_last_capture_meta["height"]),
                    "primary": bool(_last_capture_meta.get("primary", True)),
                }
        sel = "cursor"

    monitors = get_monitors()
    if not monitors:
        return {
            "index": 0,
            "left": 0,
            "top": 0,
            "width": 1920,
            "height": 1080,
            "primary": True,
        }

    if sel == "primary":
        for m in monitors:
            if m["primary"]:
                return dict(m)
        return dict(monitors[0])

    if sel == "secondary":
        for m in monitors:
            if not m["primary"]:
                return dict(m)
        return dict(monitors[1] if len(monitors) > 1 else monitors[0])

    if sel.isdigit():
        idx = int(sel)
        for m in monitors:
            if m["index"] == idx:
                return dict(m)
        return dict(monitors[min(idx, len(monitors) - 1)])

    # Default: "cursor"
    cx, cy = get_cursor_pos()
    cursor_mon = _monitor_containing_point(monitors, cx, cy)
    if cursor_mon is None:
        cursor_mon = next((dict(m) for m in monitors if m["primary"]), dict(monitors[0]))

    if len(monitors) >= 2:
        root_under_cursor = _get_root_window_at_point(cx, cy)
        title_under_cursor = _get_window_title(root_under_cursor)
        fg_hwnd = int(_user32.GetForegroundWindow() or 0)
        fg_title = _get_window_title(fg_hwnd)

        if _is_jarvis_hud_title(title_under_cursor):
            return _pick_non_hud_monitor(monitors, int(cursor_mon["index"]))

        if _is_jarvis_hud_title(fg_title):
            hud_mon: Optional[Dict[str, Any]] = None
            if fg_hwnd:
                rect = _RECT()
                if _user32.GetWindowRect(fg_hwnd, ctypes.byref(rect)):
                    mid_x = int((rect.left + rect.right) // 2)
                    mid_y = int((rect.top + rect.bottom) // 2)
                    hud_mon = _monitor_containing_point(monitors, mid_x, mid_y)
            hud_idx = int(hud_mon["index"]) if hud_mon is not None else int(cursor_mon["index"])
            if int(cursor_mon["index"]) == hud_idx:
                return _pick_non_hud_monitor(monitors, hud_idx)

    return cursor_mon


def get_last_capture() -> Tuple[Optional[bytes], Optional[Dict[str, Any]]]:
    """Return the most recently captured PNG bytes and its monitor metadata."""
    with _capture_lock:
        meta = dict(_last_capture_meta) if _last_capture_meta is not None else None
        return (_last_capture_png, meta)


def set_last_capture(png_bytes: bytes, meta: Optional[Dict[str, Any]] = None) -> None:
    """Store PNG bytes (e.g. from clipboard or image file) in the active Live vision buffer."""
    global _last_capture_png, _last_capture_meta
    if not png_bytes:
        return
    with _capture_lock:
        _last_capture_png = bytes(png_bytes)
        _last_capture_meta = dict(meta) if isinstance(meta, dict) else {"source": "file", "ts": time.time()}


def set_active_circle_region(
    rect: Dict[str, Any], crop_png: Optional[bytes] = None
) -> Dict[str, Any]:
    """Store the latest user-circled region metadata and optional 1:1 cropped PNG."""
    global _active_circle_rect, _active_circle_png
    if not isinstance(rect, dict):
        raise ValueError("rect must be a dict")

    left = int(rect.get("left", 0))
    top = int(rect.get("top", 0))
    width = max(1, int(rect.get("width", 1)))
    height = max(1, int(rect.get("height", 1)))
    circle_cx = int(rect.get("circle_cx", left + width // 2))
    circle_cy = int(rect.get("circle_cy", top + height // 2))

    clean_rect: Dict[str, Any] = {
        "left": left,
        "top": top,
        "width": width,
        "height": height,
        "circle_cx": circle_cx,
        "circle_cy": circle_cy,
        "ts": time.time(),
    }
    raw_mon = rect.get("monitor")
    if isinstance(raw_mon, dict) and all(
        k in raw_mon for k in ("left", "top", "width", "height")
    ):
        clean_rect["monitor"] = {
            "index": int(raw_mon.get("index", 0)),
            "left": int(raw_mon["left"]),
            "top": int(raw_mon["top"]),
            "width": max(1, int(raw_mon["width"])),
            "height": max(1, int(raw_mon["height"])),
            "primary": bool(raw_mon.get("primary", True)),
        }

    with _circle_lock:
        _active_circle_rect = clean_rect
        _active_circle_png = bytes(crop_png) if crop_png else None
    return dict(clean_rect)


def get_active_circle_region(
    max_age_s: float = 25.0,
) -> Optional[Tuple[Dict[str, Any], Optional[bytes]]]:
    """Return active circled region `(rect_dict, crop_png)` if younger than ``max_age_s``."""
    with _circle_lock:
        if _active_circle_rect is None:
            return None
        ts = float(_active_circle_rect.get("ts", 0.0) or 0.0)
        if max_age_s > 0.0 and (time.time() - ts) > float(max_age_s):
            return None
        rect_copy = dict(_active_circle_rect)
        if isinstance(_active_circle_rect.get("monitor"), dict):
            rect_copy["monitor"] = dict(_active_circle_rect["monitor"])
        return (rect_copy, _active_circle_png)


def clear_active_circle_region() -> None:
    """Clear any stored Hold & Circle region."""
    global _active_circle_rect, _active_circle_png
    with _circle_lock:
        _active_circle_rect = None
        _active_circle_png = None


# ---------------------------------------------------------------------------
# Pure numpy downscale & pure stdlib PNG encoder
# ---------------------------------------------------------------------------


def _downscale_rgb_bilinear(rgb: np.ndarray, new_w: int, new_h: int) -> np.ndarray:
    """Fast fixed-point separable bilinear downscale in pure numpy for crisp UI text."""
    h, w, _ = rgb.shape
    if w == new_w and h == new_h:
        return np.ascontiguousarray(rgb, dtype=np.uint8)

    # Vertical pass first (reduces row count early, uint16 halves memory bandwidth vs float32)
    ys = np.linspace(0.0, max(0, h - 1), new_h, dtype=np.float32)
    y0 = np.floor(ys).astype(np.int32)
    y1 = np.minimum(y0 + 1, h - 1)
    wy = np.round((ys - y0) * 256.0).astype(np.uint16)[:, None, None]
    iy = (256 - wy).astype(np.uint16)
    vert = (
        rgb[y0].astype(np.uint16) * iy + rgb[y1].astype(np.uint16) * wy + 128
    ) >> 8

    # Horizontal pass
    xs = np.linspace(0.0, max(0, w - 1), new_w, dtype=np.float32)
    x0 = np.floor(xs).astype(np.int32)
    x1 = np.minimum(x0 + 1, w - 1)
    wx = np.round((xs - x0) * 256.0).astype(np.uint16)[None, :, None]
    ix = (256 - wx).astype(np.uint16)
    out = (vert[:, x0] * ix + vert[:, x1] * wx + 128) >> 8
    return np.ascontiguousarray(out.astype(np.uint8))


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type)
    crc = zlib.crc32(data, crc) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _encode_rgb_png(rgb: np.ndarray, compress_level: int = 1) -> bytes:
    """Encode an HxWx3 uint8 RGB numpy array into valid 8-bit RGB PNG bytes."""
    rgb_c = np.ascontiguousarray(rgb, dtype=np.uint8)
    height, width, channels = rgb_c.shape
    if channels != 3:
        raise ValueError(f"Expected 3 RGB channels, got {channels}")

    # Prepend filter type 0 (None) to each scanline
    raw = np.empty((height, width * 3 + 1), dtype=np.uint8)
    raw[:, 0] = 0
    raw[:, 1:] = rgb_c.reshape(height, width * 3)
    compressed = zlib.compress(raw.tobytes(), level=compress_level)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )


_FONT_5X7: Dict[str, Tuple[str, ...]] = {
    "0": (
        "01110",
        "10001",
        "10011",
        "10101",
        "11001",
        "10001",
        "01110",
    ),
    "1": (
        "00100",
        "01100",
        "00100",
        "00100",
        "00100",
        "00100",
        "01110",
    ),
    "2": (
        "01110",
        "10001",
        "00001",
        "00110",
        "01000",
        "10000",
        "11111",
    ),
    "3": (
        "11110",
        "00001",
        "00001",
        "01110",
        "00001",
        "00001",
        "11110",
    ),
    "4": (
        "00010",
        "00110",
        "01010",
        "10010",
        "11111",
        "00010",
        "00010",
    ),
    "5": (
        "11111",
        "10000",
        "11110",
        "00001",
        "00001",
        "10001",
        "01110",
    ),
    "6": (
        "00110",
        "01000",
        "10000",
        "11110",
        "10001",
        "10001",
        "01110",
    ),
    "7": (
        "11111",
        "00001",
        "00010",
        "00100",
        "01000",
        "01000",
        "01000",
    ),
    "8": (
        "01110",
        "10001",
        "10001",
        "01110",
        "10001",
        "10001",
        "01110",
    ),
    "9": (
        "01110",
        "10001",
        "10001",
        "01111",
        "00001",
        "00010",
        "01100",
    ),
}

_FONT_5X7_MASKS: Dict[str, np.ndarray] = {
    ch: np.array([[c == "1" for c in row] for row in rows], dtype=bool)
    for ch, rows in _FONT_5X7.items()
}


def _draw_digit_pill(img: np.ndarray, digit: str, cx: int, cy: int) -> None:
    """Stamp a tiny 5x7 bitmap digit on a dark translucent backing pill onto img in-place."""
    mask = _FONT_5X7_MASKS.get(digit)
    if mask is None:
        return
    h, w, _ = img.shape
    gh, gw = mask.shape  # 7, 5
    pad_x, pad_y = 2, 2
    pill_w = gw + 2 * pad_x  # 9
    pill_h = gh + 2 * pad_y  # 11

    x0 = max(0, min(w - pill_w, cx - pill_w // 2))
    y0 = max(0, min(h - pill_h, cy - pill_h // 2))
    x1 = x0 + pill_w
    y1 = y0 + pill_h
    if x1 > w or y1 > h:
        return

    # Blend dark navy backing pill (~78% opacity) so digits pop on light and dark screens
    patch = img[y0:y1, x0:x1].astype(np.uint16)
    bg_tint = np.array([8, 12, 18], dtype=np.uint16) * 78
    img[y0:y1, x0:x1] = ((patch * 22 + bg_tint) // 100).astype(np.uint8)

    # Stamp crisp cyan-white 5x7 glyph pixels
    glyph_region = img[y0 + pad_y : y0 + pad_y + gh, x0 + pad_x : x0 + pad_x + gw]
    glyph_region[mask] = (186, 246, 255)


def _draw_coordinate_ruler(rgb: np.ndarray) -> np.ndarray:
    """Overlay subtle 0..1000 edge ruler ticks, 1..9 labels, and faint dotted guides on RGB image.

    Modifies ONLY the captured PNG sent to Gemini (never drawn on the user's real screen).
    Runs in pure numpy in a few milliseconds.
    """
    h, w, _ = rgb.shape
    if w < 60 or h < 60:
        return rgb

    img = rgb if rgb.flags.writeable else rgb.copy()

    # Precompute integer blend constants (~12% alpha cyan for dotted guide ticks)
    guide_tint = np.array([0, 220, 255], dtype=np.uint16) * 12
    tick_color = np.array([34, 211, 238], dtype=np.uint8)
    outline_tint = np.array([8, 12, 18], dtype=np.uint16) * 65

    tick_len = 8
    minor_len = 4
    guide_ys = np.arange(18, max(18, h - tick_len - 2), 6, dtype=np.int32)
    guide_xs = np.arange(18, max(18, w - tick_len - 2), 6, dtype=np.int32)

    # Subtle 4px minor half-ticks at 50, 150, ..., 950 along all 4 borders
    for mv in range(50, 1000, 100):
        mx = int(round((mv / 1000.0) * (w - 1)))
        my = int(round((mv / 1000.0) * (h - 1)))
        img[0:minor_len, mx] = tick_color
        img[h - minor_len : h, mx] = tick_color
        img[my, 0:minor_len] = tick_color
        img[my, w - minor_len : w] = tick_color

    # Major ticks, faint dotted guides, and '1'..'9' labels at 100..900
    for idx in range(1, 10):
        val = idx * 100
        ix = int(round((val / 1000.0) * (w - 1)))
        iy = int(round((val / 1000.0) * (h - 1)))
        digit = str(idx)

        # Ultra-faint dotted vertical & horizontal guide ticks (~12% alpha)
        if guide_ys.size > 0:
            col = img[guide_ys, ix].astype(np.uint16)
            img[guide_ys, ix] = ((col * 88 + guide_tint) // 100).astype(np.uint8)
        if guide_xs.size > 0:
            row = img[iy, guide_xs].astype(np.uint16)
            img[iy, guide_xs] = ((row * 88 + guide_tint) // 100).astype(np.uint8)

        # Crisp 1px top/bottom ticks with subtle 1px dark flank for contrast on any background
        for flank_x in (ix - 1, ix + 1):
            if 0 <= flank_x < w:
                img[0:tick_len, flank_x] = (
                    (img[0:tick_len, flank_x].astype(np.uint16) * 35 + outline_tint) // 100
                ).astype(np.uint8)
                img[h - tick_len : h, flank_x] = (
                    (img[h - tick_len : h, flank_x].astype(np.uint16) * 35 + outline_tint) // 100
                ).astype(np.uint8)
        img[0:tick_len, ix] = tick_color
        img[h - tick_len : h, ix] = tick_color

        # Crisp 1px left/right ticks with subtle 1px dark flank
        for flank_y in (iy - 1, iy + 1):
            if 0 <= flank_y < h:
                img[flank_y, 0:tick_len] = (
                    (img[flank_y, 0:tick_len].astype(np.uint16) * 35 + outline_tint) // 100
                ).astype(np.uint8)
                img[flank_y, w - tick_len : w] = (
                    (img[flank_y, w - tick_len : w].astype(np.uint16) * 35 + outline_tint) // 100
                ).astype(np.uint8)
        img[iy, 0:tick_len] = tick_color
        img[iy, w - tick_len : w] = tick_color

        # Tiny '1'..'9' labels along top and left border strips
        _draw_digit_pill(img, digit, ix, tick_len + 6)
        _draw_digit_pill(img, digit, tick_len + 5, iy)

    return img


def _bitblt_rgb(left: int, top: int, width: int, height: int) -> np.ndarray:
    """Capture an arbitrary physical virtual-screen rectangle via Win32 GDI BitBlt as HxWx3 uint8 RGB."""
    ensure_dpi_aware()
    w = max(1, int(width))
    h = max(1, int(height))

    hdc_screen = None
    hdc_mem = None
    hbitmap = None
    old_obj = None

    try:
        hdc_screen = _user32.GetDC(None)
        if not hdc_screen:
            raise OSError("GetDC(0) falhou ao capturar a tela.")

        hdc_mem = _gdi32.CreateCompatibleDC(hdc_screen)
        if not hdc_mem:
            raise OSError("CreateCompatibleDC falhou ao capturar a tela.")

        hbitmap = _gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
        if not hbitmap:
            raise OSError("CreateCompatibleBitmap falhou ao capturar a tela.")

        old_obj = _gdi32.SelectObject(hdc_mem, hbitmap)
        if not old_obj:
            raise OSError("SelectObject falhou ao capturar a tela.")

        ok = _gdi32.BitBlt(
            hdc_mem,
            0,
            0,
            w,
            h,
            hdc_screen,
            int(left),
            int(top),
            SRCCOPY,
        )
        if not ok:
            err = ctypes.get_last_error()
            raise OSError(f"BitBlt falhou (Win32 error {err}).")

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        buf_size = w * h * 4
        buf = ctypes.create_string_buffer(buf_size)
        scanlines = _gdi32.GetDIBits(
            hdc_mem,
            hbitmap,
            0,
            h,
            buf,
            ctypes.byref(bmi),
            DIB_RGB_COLORS,
        )
        if scanlines <= 0:
            err = ctypes.get_last_error()
            raise OSError(f"GetDIBits falhou (Win32 error {err}).")
    finally:
        if hdc_mem and old_obj:
            _gdi32.SelectObject(hdc_mem, old_obj)
        if hbitmap:
            _gdi32.DeleteObject(hbitmap)
        if hdc_mem:
            _gdi32.DeleteDC(hdc_mem)
        if hdc_screen:
            _user32.ReleaseDC(None, hdc_screen)

    bgra = np.frombuffer(buf, dtype=np.uint8).reshape((h, w, 4))
    return np.ascontiguousarray(bgra[:, :, 2::-1])


def _draw_thick_segment_rgb(
    rgb: np.ndarray,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    color: Tuple[int, int, int],
    radius: int,
    alpha: float,
) -> None:
    """Blend a thick anti-aliased-looking line segment onto an RGB uint8 image in-place."""
    h, w, _ = rgb.shape
    dist = math.hypot(x1 - x0, y1 - y0)
    steps = max(1, int(math.ceil(dist)))
    xs = np.linspace(x0, x1, steps + 1)
    ys = np.linspace(y0, y1, steps + 1)

    ix = np.clip(np.rint(xs).astype(np.int32), 0, w - 1)
    iy = np.clip(np.rint(ys).astype(np.int32), 0, h - 1)

    mask = np.zeros((h, w), dtype=bool)
    r = max(0, int(radius))
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            if (dx * dx + dy * dy) <= (r * r + 1):
                px = np.clip(ix + dx, 0, w - 1)
                py = np.clip(iy + dy, 0, h - 1)
                mask[py, px] = True

    if not np.any(mask):
        return
    if alpha >= 0.99:
        rgb[mask] = color
    else:
        a = float(max(0.0, min(1.0, alpha)))
        inv = 1.0 - a
        col_arr = np.array(color, dtype=np.float32) * a
        rgb[mask] = np.clip(
            rgb[mask].astype(np.float32) * inv + col_arr, 0, 255
        ).astype(np.uint8)


def _draw_stroke_on_rgb(
    rgb: np.ndarray, stroke_points: Optional[List[Tuple[float, float]]]
) -> np.ndarray:
    """Render a glowing cyan stroke polyline (halo + crisp core) onto an RGB crop."""
    if not stroke_points or len(stroke_points) < 2:
        return rgb
    out = rgb.copy() if not rgb.flags.writeable else rgb
    pts: List[Tuple[float, float]] = []
    for pt in stroke_points:
        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
            try:
                pts.append((float(pt[0]), float(pt[1])))
            except (TypeError, ValueError):
                continue
    if len(pts) < 2:
        return out
    # Soft outer cyan halo + bright inner cyan core
    for (x0, y0), (x1, y1) in zip(pts[:-1], pts[1:]):
        _draw_thick_segment_rgb(out, x0, y0, x1, y1, (8, 145, 178), radius=3, alpha=0.55)
    for (x0, y0), (x1, y1) in zip(pts[:-1], pts[1:]):
        _draw_thick_segment_rgb(out, x0, y0, x1, y1, (34, 211, 238), radius=1, alpha=0.95)
    return out


def capture_screen_rgb(
    monitor: str = "cursor",
) -> Tuple[np.ndarray, Dict[str, Any], str]:
    """Capture the selected monitor at 1:1 native resolution.

    Returns ``(rgb_uint8_hxwx3, monitor_meta_dict, active_window_title)``.
    """
    ensure_dpi_aware()
    mon = select_monitor(monitor)
    left = int(mon["left"])
    top = int(mon["top"])
    width = int(mon["width"])
    height = int(mon["height"])

    rgb = _bitblt_rgb(left, top, width, height)
    active_window = get_active_window_title()
    meta: Dict[str, Any] = {
        "index": int(mon["index"]),
        "left": left,
        "top": top,
        "width": width,
        "height": height,
        "primary": bool(mon["primary"]),
        "active_window": active_window,
    }
    return (rgb, meta, active_window)


def capture_region_png(
    left: int,
    top: int,
    width: int,
    height: int,
    stroke_points: Optional[List[Tuple[float, float]]] = None,
) -> bytes:
    """Capture an exact virtual-screen region at 1:1 native pixels and optionally draw an ink loop."""
    rgb = _bitblt_rgb(int(left), int(top), max(1, int(width)), max(1, int(height)))
    if stroke_points:
        rgb = _draw_stroke_on_rgb(rgb, stroke_points)
    return _encode_rgb_png(rgb, compress_level=1)


def capture_screen_png(
    monitor: str = "cursor",
    max_width: int = 1280,
    draw_grid: bool = False,
) -> Tuple[bytes, Dict[str, Any]]:
    """Capture the selected monitor via Win32 GDI and return (png_bytes, metadata).

    Defaults to ``draw_grid=False`` for clean, unobstructed screenshots (ideal for
    Live video context and dedicated Gemini Flash visual grounding). Pass
    ``draw_grid=True`` explicitly to render subtle 0..1000 edge ruler ticks and
    1..9 labels onto the captured PNG.
    """
    rgb, base_meta, active_window = capture_screen_rgb(monitor)
    width = int(base_meta["width"])
    height = int(base_meta["height"])

    out_w, out_h = width, height
    if max_width and width > max_width:
        out_w = int(max_width)
        out_h = max(1, int(round(height * (float(out_w) / float(width)))))
        rgb = _downscale_rgb_bilinear(rgb, out_w, out_h)

    if draw_grid:
        rgb = _draw_coordinate_ruler(rgb)

    png_bytes = _encode_rgb_png(rgb, compress_level=1)

    meta: Dict[str, Any] = {
        "index": int(base_meta["index"]),
        "left": int(base_meta["left"]),
        "top": int(base_meta["top"]),
        "width": width,
        "height": height,
        "primary": bool(base_meta["primary"]),
        "captured_width": out_w,
        "captured_height": out_h,
        "grid": bool(draw_grid),
        "active_window": active_window,
        "ts": time.time(),
    }

    with _capture_lock:
        global _last_capture_png, _last_capture_meta
        _last_capture_png = png_bytes
        _last_capture_meta = dict(meta)

    return (png_bytes, meta)


# ---------------------------------------------------------------------------
# Overlay broadcast helper & mouse click helper
# ---------------------------------------------------------------------------


def _broadcast_overlay(payload: Dict[str, Any]) -> int:
    """Broadcast an overlay command to connected desktop helper SSE clients."""
    try:
        from openjarvis.server.desktop_routes import broadcast_overlay_event

        return int(broadcast_overlay_event(payload))
    except Exception as exc:
        logger.debug("Overlay broadcast skipped: %s", exc)
        return 0


def _clamp_norm(val: Any, default: float = 500.0) -> float:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(num):
        return default
    return max(0.0, min(1000.0, num))


def _parse_optional_norm(val: Any) -> Optional[float]:
    """Parse an optional normalized coordinate in [0, 1000], returning None if missing/invalid."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, str) and not val.strip():
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    if num < 0.0 or num > 1000.0:
        return None
    return num


def _parse_bool_strict(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() == "true"
    return False


# ---------------------------------------------------------------------------
# Windows UI Automation pixel-perfect element lookup
# ---------------------------------------------------------------------------

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def _rect_overlaps_monitor(
    rect: _RECT,
    mon: Dict[str, Any],
    min_overlap: int = 20,
    min_dim: int = 30,
) -> bool:
    """Return True if a Win32 _RECT meaningfully overlaps the target monitor bounds."""
    w = int(rect.right - rect.left)
    h = int(rect.bottom - rect.top)
    if w < min_dim or h < min_dim:
        return False
    m_left = int(mon["left"])
    m_top = int(mon["top"])
    m_right = m_left + int(mon["width"])
    m_bottom = m_top + int(mon["height"])
    ov_w = min(int(rect.right), m_right) - max(int(rect.left), m_left)
    ov_h = min(int(rect.bottom), m_bottom) - max(int(rect.top), m_top)
    return ov_w >= min_overlap and ov_h >= min_overlap


def _list_monitor_window_hwnds(mon: Dict[str, Any], limit: int = 12) -> Tuple[List[int], int]:
    """Return visible non-minimized non-HUD top-level HWNDs overlapping ``mon`` in Z-order.

    The foreground window is placed first whenever it overlaps ``mon`` and is not
    an OpenJarvis / J.A.R.V.I.S. HUD window. Visible Windows taskbar windows
    (``Shell_TrayWnd``, ``Shell_SecondaryTrayWnd``) overlapping ``mon`` are always
    included even when their window title is empty, so clicking taskbar buttons
    (Start/Iniciar, pinned apps, system tray) works via UI Automation.
    """
    ensure_dpi_aware()
    normal: List[int] = []
    taskbars: List[int] = []
    seen: set[int] = set()
    fg_candidate = 0

    def _classify_hwnd(hwnd: int, allow_untitled: bool = False) -> Optional[bool]:
        """Return True for taskbar, False for normal window, or None if rejected."""
        if not hwnd or hwnd in seen:
            return None
        if not _user32.IsWindowVisible(hwnd):
            return None
        if _user32.IsIconic(hwnd):
            return None
        title = _get_window_title(hwnd)
        if _is_jarvis_hud_title(title):
            return None
        cls_name = _get_window_class(hwnd)
        is_taskbar = cls_name in _TASKBAR_WINDOW_CLASSES
        if not is_taskbar and not title and not allow_untitled:
            return None
        rect = _RECT()
        if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        if is_taskbar:
            if not _rect_overlaps_monitor(rect, mon, min_overlap=10, min_dim=16):
                return None
        else:
            if not _rect_overlaps_monitor(rect, mon, min_overlap=20, min_dim=30):
                return None
        return is_taskbar

    try:
        fg = int(_user32.GetForegroundWindow() or 0)
        fg_kind = _classify_hwnd(fg, allow_untitled=True)
        if fg_kind is not None:
            normal.append(fg)
            seen.add(fg)
            fg_candidate = fg
    except Exception:
        pass

    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        h_int = int(hwnd or 0)
        try:
            kind = _classify_hwnd(h_int, allow_untitled=False)
            if kind is True:
                taskbars.append(h_int)
                seen.add(h_int)
            elif kind is False and len(normal) < limit:
                normal.append(h_int)
                seen.add(h_int)
        except Exception:
            pass
        return True

    try:
        cb = _WNDENUMPROC(_enum_cb)
        _user32.EnumWindows(cb, 0)
    except Exception:
        pass

    if taskbars:
        max_normal = max(0, limit - len(taskbars))
        if fg_candidate and max_normal == 0 and normal:
            ordered = normal[:1] + taskbars
        else:
            ordered = normal[:max_normal] + taskbars
    else:
        ordered = normal[:limit]

    return (ordered, fg_candidate)


_UIA_LOOKUP_PS_SCRIPT = r"""
$ProgressPreference = 'SilentlyContinue'
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

try {
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class OjDpiHelper {
    [DllImport("user32.dll", SetLastError = true)]
    public static extern bool SetProcessDpiAwarenessContext(IntPtr dpiContext);

    [DllImport("user32.dll", SetLastError = true)]
    public static extern bool SetProcessDPIAware();
}
'@
    $dpiOk = $false
    try { $dpiOk = [OjDpiHelper]::SetProcessDpiAwarenessContext([IntPtr](-4)) } catch {}
    if (-not $dpiOk) {
        try { [void][OjDpiHelper]::SetProcessDPIAware() } catch {}
    }
} catch {}

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

$sw = [System.Diagnostics.Stopwatch]::StartNew()
$inv = [System.Globalization.CultureInfo]::InvariantCulture

$targetRaw = $env:OJ_UIA_TARGET
if ([string]::IsNullOrWhiteSpace($targetRaw)) { exit 0 }

$monLeft   = [double]::Parse($env:OJ_UIA_MON_LEFT,   $inv)
$monTop    = [double]::Parse($env:OJ_UIA_MON_TOP,    $inv)
$monRight  = [double]::Parse($env:OJ_UIA_MON_RIGHT,  $inv)
$monBottom = [double]::Parse($env:OJ_UIA_MON_BOTTOM, $inv)
$monArea   = [Math]::Max(1.0, ($monRight - $monLeft) * ($monBottom - $monTop))

$fgHwnd = [int64]0
[void][int64]::TryParse($env:OJ_UIA_FG_HWND, [ref]$fgHwnd)
$hwndCsv = $env:OJ_UIA_HWNDS

function Normalize-UiaText([string]$s) {
    if ([string]::IsNullOrWhiteSpace($s)) { return '' }
    $nfd = $s.Normalize([System.Text.NormalizationForm]::FormD)
    $noAcc = [regex]::Replace($nfd, '\p{Mn}', '')
    $low = $noAcc.ToLowerInvariant()
    return ([regex]::Replace($low, '\s+', ' ')).Trim()
}

function Test-JarvisHud([string]$s) {
    if ([string]::IsNullOrWhiteSpace($s)) { return $false }
    $low = $s.ToLowerInvariant()
    return ($low.Contains('openjarvis') -or $low.Contains('j.a.r.v.i.s'))
}

$qNorm = Normalize-UiaText $targetRaw
if ([string]::IsNullOrEmpty($qNorm)) { exit 0 }

[string[]]$qTokens = @([regex]::Split($qNorm, '[^\p{L}\p{N}]+') | Where-Object { $_.Length -gt 0 })
$qWordRe = New-Object System.Text.RegularExpressions.Regex(
    ('(?<![\p{L}\p{N}])' + [regex]::Escape($qNorm) + '(?![\p{L}\p{N}])'),
    [System.Text.RegularExpressions.RegexOptions]::Compiled
)

function Score-UiaText([string]$candNorm) {
    if ([string]::IsNullOrEmpty($candNorm)) { return 0 }
    if ($candNorm -eq $qNorm) { return 100 }
    if ($candNorm.StartsWith($qNorm, [System.StringComparison]::Ordinal)) { return 85 }
    if ($qWordRe.IsMatch($candNorm)) { return 75 }
    if ($candNorm.Contains($qNorm)) { return 60 }
    if ($qTokens.Length -gt 0) {
        $allPresent = $true
        foreach ($tok in $qTokens) {
            if (-not $candNorm.Contains($tok)) {
                $allPresent = $false
                break
            }
        }
        if ($allPresent) { return 50 }
    }
    return 0
}

$ctProp = [System.Windows.Automation.AutomationElement]::ControlTypeProperty
$primaryTypes = @(
    [System.Windows.Automation.ControlType]::Button,
    [System.Windows.Automation.ControlType]::Hyperlink,
    [System.Windows.Automation.ControlType]::TabItem,
    [System.Windows.Automation.ControlType]::MenuItem,
    [System.Windows.Automation.ControlType]::Edit
)
$secondaryTypes = @(
    [System.Windows.Automation.ControlType]::ListItem,
    [System.Windows.Automation.ControlType]::CheckBox,
    [System.Windows.Automation.ControlType]::RadioButton,
    [System.Windows.Automation.ControlType]::ComboBox,
    [System.Windows.Automation.ControlType]::TreeItem
)
$textType = [System.Windows.Automation.ControlType]::Text

$priMap = @{}
foreach ($t in $primaryTypes)   { $priMap[[int]$t.Id] = 3 }
foreach ($t in $secondaryTypes) { $priMap[[int]$t.Id] = 2 }
$priMap[[int]$textType.Id] = 1

$allTypes = @($primaryTypes + $secondaryTypes + @($textType))
$ctConds = New-Object 'System.Collections.Generic.List[System.Windows.Automation.Condition]'
foreach ($t in $allTypes) {
    [void]$ctConds.Add((New-Object System.Windows.Automation.PropertyCondition($ctProp, $t)))
}
$typeCond = New-Object System.Windows.Automation.OrCondition($ctConds.ToArray())
$notOffscreenCond = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::IsOffscreenProperty,
    $false
)
$searchCond = New-Object System.Windows.Automation.AndCondition($typeCond, $notOffscreenCond)

$winElems = New-Object 'System.Collections.Generic.List[System.Windows.Automation.AutomationElement]'
$seenHandles = New-Object 'System.Collections.Generic.HashSet[int64]'

if (-not [string]::IsNullOrWhiteSpace($hwndCsv)) {
    foreach ($tok in $hwndCsv.Split(',')) {
        $hVal = [int64]0
        if ([int64]::TryParse($tok.Trim(), [ref]$hVal) -and $hVal -ne 0 -and $seenHandles.Add($hVal)) {
            try {
                $ptr = if ([IntPtr]::Size -eq 8) { [IntPtr]::new([int64]$hVal) } else { [IntPtr]::new([int32]$hVal) }
                $el = [System.Windows.Automation.AutomationElement]::FromHandle($ptr)
                if ($null -ne $el) {
                    $wName = ''
                    try { $wName = [string]$el.Current.Name } catch {}
                    if (-not (Test-JarvisHud $wName)) {
                        [void]$winElems.Add($el)
                    }
                }
            } catch {}
        }
    }
}

if ($winElems.Count -eq 0) {
    try {
        $root = [System.Windows.Automation.AutomationElement]::RootElement
        $children = $root.FindAll(
            [System.Windows.Automation.TreeScope]::Children,
            [System.Windows.Automation.Condition]::TrueCondition
        )
        $others = New-Object 'System.Collections.Generic.List[System.Windows.Automation.AutomationElement]'
        for ($i = 0; $i -lt $children.Count; $i++) {
            $w = $children.Item($i)
            try {
                if ($w.Current.IsOffscreen) { continue }
                $wName = [string]$w.Current.Name
                if (Test-JarvisHud $wName) { continue }
                $wr = $w.Current.BoundingRectangle
                if ($wr.IsEmpty -or [double]::IsNaN($wr.Width) -or [double]::IsNaN($wr.Height)) { continue }
                if ($wr.Width -lt 30 -or $wr.Height -lt 30) { continue }
                $ovW = [Math]::Min($wr.Right, $monRight) - [Math]::Max($wr.Left, $monLeft)
                $ovH = [Math]::Min($wr.Bottom, $monBottom) - [Math]::Max($wr.Top, $monTop)
                if ($ovW -lt 20 -or $ovH -lt 20) { continue }
                $nh = [int64]$w.Current.NativeWindowHandle
                if ($fgHwnd -ne 0 -and $nh -eq $fgHwnd) {
                    [void]$winElems.Add($w)
                } else {
                    [void]$others.Add($w)
                }
            } catch {}
        }
        foreach ($o in $others) { [void]$winElems.Add($o) }
    } catch {}
}

$cr = New-Object System.Windows.Automation.CacheRequest
$cr.Add([System.Windows.Automation.AutomationElement]::NameProperty)
$cr.Add([System.Windows.Automation.AutomationElement]::AutomationIdProperty)
$cr.Add([System.Windows.Automation.AutomationElement]::ControlTypeProperty)
$cr.Add([System.Windows.Automation.AutomationElement]::BoundingRectangleProperty)
$cr.Add([System.Windows.Automation.AutomationElement]::IsOffscreenProperty)
$cr.TreeScope = [System.Windows.Automation.TreeScope]::Element

$bestScore   = 0
$bestCtrlPri = 0
$bestAid     = -1
$bestWinIdx  = 999999
$bestWinHwnd = [int64]0
$bestArea    = [double]::PositiveInfinity
$bestNameLen = 999999
$bestCx      = 0.0
$bestCy      = 0.0
$bestName    = ''

for ($wIdx = 0; $wIdx -lt $winElems.Count; $wIdx++) {
    if ($sw.ElapsedMilliseconds -ge 4200) { break }
    $win = $winElems[$wIdx]
    $curWinHwnd = [int64]0
    try { $curWinHwnd = [int64]$win.Current.NativeWindowHandle } catch {}
    $found = $null
    $scope = $null
    try {
        $scope = $cr.Activate()
        $found = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants, $searchCond)
    } catch {
        $found = $null
    } finally {
        if ($null -ne $scope) { $scope.Dispose() }
    }
    if ($null -eq $found) { continue }

    $count = $found.Count
    for ($i = 0; $i -lt $count; $i++) {
        if (($i -band 255) -eq 0 -and $sw.ElapsedMilliseconds -ge 4500) { break }
        $el = $found.Item($i)
        try {
            $cached = $el.Cached
            if ($cached.IsOffscreen) { continue }
            $r = $cached.BoundingRectangle
            if ($r.IsEmpty) { continue }
            if ([double]::IsNaN($r.Left) -or [double]::IsNaN($r.Top) -or [double]::IsNaN($r.Width) -or [double]::IsNaN($r.Height)) { continue }
            if ([double]::IsInfinity($r.Left) -or [double]::IsInfinity($r.Top) -or [double]::IsInfinity($r.Width) -or [double]::IsInfinity($r.Height)) { continue }
            if ($r.Width -le 2.0 -or $r.Height -le 2.0) { continue }

            $cx = $r.Left + ($r.Width * 0.5)
            $cy = $r.Top + ($r.Height * 0.5)
            if ($cx -lt $monLeft -or $cx -ge $monRight -or $cy -lt $monTop -or $cy -ge $monBottom) { continue }

            $area = $r.Width * $r.Height
            if ($area -gt ($monArea * 0.65)) { continue }

            $rawName = [string]$cached.Name
            $rawAid  = [string]$cached.AutomationId
            $nameNorm = Normalize-UiaText $rawName
            $aidNorm  = Normalize-UiaText $rawAid

            $nameScore = Score-UiaText $nameNorm
            $aidScore  = Score-UiaText $aidNorm

            if ($nameScore -gt 0) {
                $score = $nameScore
            } elseif ($aidScore -ge 60) {
                $score = [int][Math]::Floor($aidScore * 0.85)
            } else {
                continue
            }

            $ct = $cached.ControlType
            $ctrlPri = 1
            if ($null -ne $ct -and $priMap.ContainsKey([int]$ct.Id)) {
                $ctrlPri = [int]$priMap[[int]$ct.Id]
            }

            if ($ctrlPri -eq 1 -and -not ($score -ge 85 -and $wIdx -eq 0)) { continue }
            if ($wIdx -gt 0 -and $score -lt 85) { continue }

            $nameLen = if ($nameNorm.Length -gt 0) { $nameNorm.Length } else { $aidNorm.Length }

            $better = $false
            if ($score -gt $bestScore) {
                $better = $true
            } elseif ($score -eq $bestScore) {
                if ($ctrlPri -gt $bestCtrlPri) {
                    $better = $true
                } elseif ($ctrlPri -eq $bestCtrlPri) {
                    if ($aidScore -gt $bestAid) {
                        $better = $true
                    } elseif ($aidScore -eq $bestAid) {
                        if ($wIdx -lt $bestWinIdx) {
                            $better = $true
                        } elseif ($wIdx -eq $bestWinIdx) {
                            if ($area -lt $bestArea) {
                                $better = $true
                            } elseif ($area -eq $bestArea -and $nameLen -lt $bestNameLen) {
                                $better = $true
                            }
                        }
                    }
                }
            }

            if ($better) {
                $bestScore   = $score
                $bestCtrlPri = $ctrlPri
                $bestAid     = $aidScore
                $bestWinIdx  = $wIdx
                $bestWinHwnd = $curWinHwnd
                $bestArea    = $area
                $bestNameLen = $nameLen
                $bestCx      = $cx
                $bestCy      = $cy
                $bestName    = if (-not [string]::IsNullOrWhiteSpace($rawName)) { $rawName.Trim() } else { $rawAid.Trim() }
            }
        } catch {}
    }

    if ($wIdx -eq 0 -and $bestScore -eq 100 -and $bestCtrlPri -ge 3) {
        break
    }
}

if ($bestScore -gt 0) {
    $outObj = [ordered]@{
        cx       = [int][Math]::Round($bestCx)
        cy       = [int][Math]::Round($bestCy)
        name     = $bestName
        score    = $bestScore
        hwnd     = $bestWinHwnd
        ctrl_pri = $bestCtrlPri
        win_idx  = $bestWinIdx
    }
    Write-Output ($outObj | ConvertTo-Json -Compress)
}
"""

_UIA_LOOKUP_PS_ENCODED: str = base64.b64encode(
    _UIA_LOOKUP_PS_SCRIPT.encode("utf-16le")
).decode("ascii")


def _find_ui_element_center(
    target_text: str, mon: Dict[str, Any]
) -> Optional[Tuple[int, int, str]]:
    """Locate a real Windows UI element on ``mon`` via UIAutomationClient and return (cx, cy, matched_name).

    Checks the foreground window first (if on ``mon`` and not the OpenJarvis HUD),
    then remaining visible top-level windows overlapping ``mon`` in Z-order.
    Returns ``None`` cleanly if no matching interactive element is found or on timeout.
    """
    query = str(target_text or "").strip()
    if not query:
        return None

    mon_left = int(mon.get("left", 0))
    mon_top = int(mon.get("top", 0))
    mon_width = max(1, int(mon.get("width", 1920)))
    mon_height = max(1, int(mon.get("height", 1080)))
    mon_right = mon_left + mon_width
    mon_bottom = mon_top + mon_height

    hwnds, fg_hwnd = _list_monitor_window_hwnds(mon, limit=12)

    env = os.environ.copy()
    env["OJ_UIA_TARGET"] = query[:160]
    env["OJ_UIA_MON_LEFT"] = str(mon_left)
    env["OJ_UIA_MON_TOP"] = str(mon_top)
    env["OJ_UIA_MON_RIGHT"] = str(mon_right)
    env["OJ_UIA_MON_BOTTOM"] = str(mon_bottom)
    env["OJ_UIA_FG_HWND"] = str(fg_hwnd)
    env["OJ_UIA_HWNDS"] = ",".join(str(h) for h in hwnds)

    try:
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-EncodedCommand",
                _UIA_LOOKUP_PS_ENCODED,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=6.0,
            creationflags=_CREATE_NO_WINDOW,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        logger.debug("UIAutomation lookup skipped/timed out for %r: %s", query, exc)
        return None

    if proc.returncode != 0 or not proc.stdout:
        return None

    for line in reversed(proc.stdout.splitlines()):
        text = line.strip()
        if not text.startswith("{"):
            continue
        try:
            data = json.loads(text)
            cx = int(data["cx"])
            cy = int(data["cy"])
            if not (mon_left <= cx < mon_right and mon_top <= cy < mon_bottom):
                return None

            matched_hwnd = int(data.get("hwnd") or 0)
            ctrl_pri = int(data.get("ctrl_pri") or 0)
            win_idx = int(data.get("win_idx") or 0)
            score = int(data.get("score") or 0)

            if ctrl_pri == 1 and not (score >= 85 and win_idx == 0):
                return None
            if win_idx > 0 and score < 85:
                return None

            if matched_hwnd and _get_window_class(matched_hwnd) not in _TASKBAR_WINDOW_CLASSES:
                actual_root = _get_root_window_at_point(cx, cy)
                if (
                    actual_root
                    and actual_root != matched_hwnd
                    and not _is_jarvis_hud_title(_get_window_title(actual_root))
                ):
                    logger.debug(
                        "Rejecting occluded UIA hit %r at (%d, %d): matched_hwnd=%s, actual_root=%s",
                        query,
                        cx,
                        cy,
                        matched_hwnd,
                        actual_root,
                    )
                    return None

            matched_name = str(data.get("name") or query).strip()[:160]
            return (cx, cy, matched_name)
        except (ValueError, KeyError, TypeError):
            continue

    return None


# ---------------------------------------------------------------------------
# Dedicated Gemini Flash box_2d visual grounder
# ---------------------------------------------------------------------------

_VISION_GROUNDING_MODELS: Tuple[str, ...] = (
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
)


def _load_vision_gemini_key() -> str:
    """Load GEMINI_API_KEY / GOOGLE_API_KEY via live_routes helper or env / ~/.openjarvis/.env."""
    try:
        from openjarvis.server.live_routes import _load_gemini_key

        key = str(_load_gemini_key() or "").strip()
        if key:
            return key
    except Exception:
        pass

    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
    if key.strip():
        return key.strip()

    candidates = (
        os.path.expanduser("~/.openjarvis/.env"),
        os.path.expanduser("~/.openjarvis/cloud-keys.env"),
    )
    seen: set[str] = set()
    for path in candidates:
        norm = os.path.normcase(os.path.abspath(path))
        if norm in seen or not os.path.isfile(path):
            continue
        seen.add(norm)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for raw in fh:
                    line = raw.strip()
                    if not line or line.startswith("#"):
                        continue
                    if line.startswith(("GEMINI_API_KEY=", "GOOGLE_API_KEY=")):
                        val = line.split("=", 1)[1].strip().strip('"').strip("'")
                        if val:
                            return val
        except OSError:
            continue
    return ""


def _parse_box2d_norm(box_2d: Any) -> Tuple[float, float, float, float]:
    """Validate Gemini ``box_2d`` ``[ymin, xmin, ymax, xmax]`` (0..1000) cleanly."""
    if not isinstance(box_2d, (list, tuple)) or len(box_2d) != 4:
        raise ValueError(
            f"box_2d must be a 4-element [ymin, xmin, ymax, xmax] sequence, got {box_2d!r}"
        )

    clamped: List[float] = []
    for item in box_2d:
        if isinstance(item, bool):
            raise ValueError(f"box_2d values must be numeric, got bool in {box_2d!r}")
        try:
            val = float(item)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"box_2d values must be numeric, got {box_2d!r}") from exc
        if not math.isfinite(val):
            raise ValueError(f"box_2d values must be finite, got {box_2d!r}")
        clamped.append(max(0.0, min(1000.0, val)))

    ymin, xmin, ymax, xmax = clamped
    if ymax < ymin:
        ymin, ymax = ymax, ymin
    if xmax < xmin:
        xmin, xmax = xmax, xmin
    if xmax <= xmin or ymax <= ymin:
        raise ValueError(
            f"box_2d has zero area after clamping: {[ymin, xmin, ymax, xmax]!r}"
        )
    return (ymin, xmin, ymax, xmax)


def _crop_box2d_to_physical_point(
    box_2d: Any,
    crop_left: int,
    crop_top: int,
    crop_w: int,
    crop_h: int,
) -> Tuple[int, int]:
    """Map normalized ``box_2d`` ``[ymin, xmin, ymax, xmax]`` within a pixel crop to physical desktop ``(px, py)``."""
    ymin, xmin, ymax, xmax = _parse_box2d_norm(box_2d)
    nx = (xmin + xmax) / 2.0
    ny = (ymin + ymax) / 2.0
    w = max(1, int(crop_w))
    h = max(1, int(crop_h))
    px = int(crop_left) + int(round((nx / 1000.0) * max(1, w - 1)))
    py = int(crop_top) + int(round((ny / 1000.0) * max(1, h - 1)))
    return (px, py)


def _compute_zoom_crop_rect(
    box_2d: Any, mon_w: int, mon_h: int
) -> Optional[Tuple[int, int, int, int]]:
    """Compute a 1:1 native zoom crop `(rx, ry, cw, ch)` relative to a monitor, or None for huge boxes."""
    ymin, xmin, ymax, xmax = _parse_box2d_norm(box_2d)
    mw = max(1, int(mon_w))
    mh = max(1, int(mon_h))
    bx1 = (xmin / 1000.0) * mw
    by1 = (ymin / 1000.0) * mh
    bx2 = (xmax / 1000.0) * mw
    by2 = (ymax / 1000.0) * mh
    bw = bx2 - bx1
    bh = by2 - by1
    if bw <= 0.0 or bh <= 0.0:
        return None
    if bw >= mw * 0.30 and bh >= mh * 0.30:
        return None

    cw = min(mw, max(480, min(640, int(round(bw * 3.0)))))
    ch = min(mh, max(360, min(480, int(round(bh * 3.0)))))
    cx = (bx1 + bx2) / 2.0
    cy = (by1 + by2) / 2.0
    rx = max(0, min(mw - cw, int(round(cx - cw / 2.0))))
    ry = max(0, min(mh - ch, int(round(cy - ch / 2.0))))
    return (rx, ry, cw, ch)


def _box2d_to_monitor_point(
    box_2d: Any, mon: Dict[str, Any]
) -> Tuple[int, int, float, float]:
    """Convert Gemini ``box_2d`` ``[ymin, xmin, ymax, xmax]`` (0..1000) to monitor coordinates.

    Returns ``(px, py, nx, ny)`` where ``(px, py)`` are physical desktop pixel
    coordinates on ``mon`` and ``(nx, ny)`` are normalized center coordinates in
    ``[0, 1000]``. Strictly preserves Gemini's ``[ymin, xmin, ymax, xmax]`` order
    (vertical Y at indices 0/2, horizontal X at indices 1/3 — never swapped).
    """
    ymin, xmin, ymax, xmax = _parse_box2d_norm(box_2d)

    nx = (xmin + xmax) / 2.0
    ny = (ymin + ymax) / 2.0

    mon_left = int(mon["left"])
    mon_top = int(mon["top"])
    mon_width = max(1, int(mon["width"]))
    mon_height = max(1, int(mon["height"]))

    px = int(round(mon_left + (nx / 1000.0) * max(1, mon_width - 1)))
    py = int(round(mon_top + (ny / 1000.0) * max(1, mon_height - 1)))
    return (px, py, nx, ny)


def _parse_vision_grounding_json(raw_text: str) -> Optional[Dict[str, Any]]:
    """Parse JSON returned by the Gemini Flash visual grounder cleanly."""
    cleaned = str(raw_text or "").strip()
    if not cleaned:
        return None
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()

    parsed: Any = None
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(cleaned[start : end + 1])
            except json.JSONDecodeError:
                return None
        else:
            return None

    if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
        parsed = parsed[0]
    return parsed if isinstance(parsed, dict) else None


def _is_model_unavailable_error(exc: Exception) -> bool:
    """Return True if an API exception indicates the model is 404/unavailable/unsupported."""
    status = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if status in (404, 503):
        return True
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in (
            "404",
            "not found",
            "not_found",
            "unavailable",
            "does not exist",
            "is not supported",
            "model not found",
        )
    )


def _call_gemini_box2d(
    client: Any,
    types: Any,
    png_bytes: bytes,
    prompt: str,
    *,
    thinking_budget: int = 0,
) -> Optional[Dict[str, Any]]:
    """Call Gemini Flash visual grounder on PNG bytes and parse `found` + `box_2d` JSON."""
    contents = [
        types.Part.from_bytes(data=png_bytes, mime_type="image/png"),
        prompt,
    ]
    config_kwargs: Dict[str, Any] = {
        "response_mime_type": "application/json",
        "temperature": 0.0,
    }
    if hasattr(types, "ThinkingConfig"):
        config_kwargs["thinking_config"] = types.ThinkingConfig(
            thinking_budget=max(0, int(thinking_budget))
        )
    config = types.GenerateContentConfig(**config_kwargs)

    response = None
    for idx, model_name in enumerate(_VISION_GROUNDING_MODELS):
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=contents,
                config=config,
            )
            break
        except Exception as exc:
            err_low = str(exc).lower()
            if "thinking" in err_low:
                try:
                    fallback_cfg = types.GenerateContentConfig(
                        response_mime_type="application/json",
                        temperature=0.0,
                    )
                    response = client.models.generate_content(
                        model=model_name,
                        contents=contents,
                        config=fallback_cfg,
                    )
                    break
                except Exception as exc2:
                    exc = exc2
            if idx + 1 < len(_VISION_GROUNDING_MODELS) and _is_model_unavailable_error(exc):
                logger.debug(
                    "Vision grounding model %s unavailable (%s); falling back to %s",
                    model_name,
                    exc,
                    _VISION_GROUNDING_MODELS[idx + 1],
                )
                continue
            logger.debug("Vision grounding failed with %s: %s", model_name, exc)
            return None

    if response is None:
        return None

    raw_text = ""
    try:
        raw_text = str(getattr(response, "text", "") or "").strip()
    except Exception:
        raw_text = ""

    if not raw_text:
        try:
            candidates = getattr(response, "candidates", None) or []
            for cand in candidates:
                content = getattr(cand, "content", None)
                parts = getattr(content, "parts", None) or []
                for part in parts:
                    if getattr(part, "thought", False):
                        continue
                    ptxt = getattr(part, "text", None)
                    if ptxt:
                        raw_text = str(ptxt).strip()
                        break
                if raw_text:
                    break
        except Exception:
            raw_text = ""

    data = _parse_vision_grounding_json(raw_text)
    if not data:
        return None

    found_val = data.get("found")
    if found_val is False or (
        isinstance(found_val, str) and found_val.strip().lower() != "true"
    ):
        return None
    if "box_2d" not in data:
        return None
    return data


def _vision_locate_element_detailed(
    target_desc: str,
    mon: Dict[str, Any],
    *,
    active_window: str = "",
    circle_region: Optional[Tuple[Dict[str, Any], Optional[bytes]]] = None,
) -> Optional[Tuple[int, int, str, str]]:
    """Locate a UI element using Circle fast-track OR 2-pass Coarse-to-Fine Gemini Flash ``box_2d``.

    Returns ``(px, py, matched_name, detail_method)`` in physical desktop coordinates.
    """
    desc = str(target_desc or "").strip()[:240]
    if not desc:
        return None

    api_key = _load_vision_gemini_key()
    if not api_key:
        logger.debug("Vision grounding skipped for %r: missing GEMINI_API_KEY", desc)
        return None

    try:
        from google import genai
        from google.genai import types
    except Exception as exc:
        logger.debug("Vision grounding unavailable (google-genai import failed): %s", exc)
        return None

    client = genai.Client(api_key=api_key)

    # Fast-Track 1:1 Circle crop if user circled a region with Ctrl+Alt
    if circle_region is not None:
        crect, cpng = circle_region
        if isinstance(crect, dict) and cpng:
            circle_prompt = (
                "You are a precise UI visual grounder analyzing a 1:1 native-resolution crop where "
                "the user drew a cyan circle.\n"
                f"Locate the EXACT clickable UI element inside/highlighted by the cyan circle described as: {desc!r}\n"
                "Return ONLY valid JSON (no markdown):\n"
                '- If visible: {"found": true, "box_2d": [ymin, xmin, ymax, xmax], "element": "short name"}\n'
                '- If not visible: {"found": false}\n'
                "Rules: box_2d is [ymin, xmin, ymax, xmax] integers 0..1000 tightly wrapping the clickable icon/button."
            )
            cdata = _call_gemini_box2d(
                client, types, cpng, circle_prompt, thinking_budget=0
            )
            if cdata is not None:
                try:
                    cpx, cpy = _crop_box2d_to_physical_point(
                        cdata["box_2d"],
                        int(crect["left"]),
                        int(crect["top"]),
                        max(1, int(crect["width"])),
                        max(1, int(crect["height"])),
                    )
                    cname = str(cdata.get("element") or desc).strip()[:160] or desc[:160]
                    return (cpx, cpy, cname, "vision_circle")
                except ValueError as exc:
                    logger.debug("Circle vision grounding invalid box_2d for %r: %s", desc, exc)

    # Pass 1 (Coarse — up to 1600px wide + thinking_budget=256)
    try:
        mon_selector = str(mon["index"]) if "index" in mon else "cursor"
        full_rgb, cap_mon, win_title = capture_screen_rgb(mon_selector)
    except Exception as exc:
        logger.debug("Vision grounding screenshot capture failed for %r: %s", desc, exc)
        return None

    eff_window = (active_window or win_title or "").strip()
    coarse_rgb = full_rgb
    cap_w = int(cap_mon["width"])
    cap_h = int(cap_mon["height"])
    if cap_w > 1600:
        cw_scaled = 1600
        ch_scaled = max(1, int(round(cap_h * (1600.0 / float(cap_w)))))
        coarse_rgb = _downscale_rgb_bilinear(full_rgb, cw_scaled, ch_scaled)
    coarse_png = _encode_rgb_png(coarse_rgb, compress_level=1)
    if not coarse_png:
        return None

    win_line = f"Active foreground window: {eff_window!r}\n" if eff_window else ""
    coarse_prompt = (
        "You are a precise UI visual grounder for Windows desktop screenshots.\n"
        f"{win_line}"
        f"Locate the EXACT clickable UI element described as: {desc!r}\n\n"
        "Localize na captura de tela o elemento de interface EXATO (botão, ícone, aba, link, "
        "campo de texto, miniatura de vídeo, item de menu ou barra de tarefas) descrito acima.\n"
        "Return ONLY valid JSON (no markdown, no explanation):\n"
        '- If visible: {"found": true, "box_2d": [ymin, xmin, ymax, xmax], "element": "short name"}\n'
        '- If clearly NOT visible on this screenshot: {"found": false}\n\n'
        "Strict rules for box_2d:\n"
        "- Exact order: [ymin, xmin, ymax, xmax] as 4 integers from 0 to 1000.\n"
        "- ymin and ymax are VERTICAL coordinates (0 = top edge, 1000 = bottom edge).\n"
        "- xmin and xmax are HORIZONTAL coordinates (0 = left edge, 1000 = right edge).\n"
        "- Fit the bounding box tightly around the exact clickable control/icon (never an outer container)."
    )

    data1 = _call_gemini_box2d(
        client, types, coarse_png, coarse_prompt, thinking_budget=256
    )
    if not data1:
        return None

    try:
        px1, py1, _nx1, _ny1 = _box2d_to_monitor_point(data1["box_2d"], cap_mon)
    except ValueError as exc:
        logger.debug("Vision grounding pass 1 invalid box_2d for %r: %s", desc, exc)
        return None

    matched_name1 = str(data1.get("element") or desc).strip()[:160] or desc[:160]

    # Pass 2 (Fine — 1:1 native-pixel zoom crop around medium/small targets)
    zoom = _compute_zoom_crop_rect(data1["box_2d"], cap_w, cap_h)
    if zoom is not None:
        rx, ry, cw, ch = zoom
        crop_rgb = np.ascontiguousarray(full_rgb[ry : ry + ch, rx : rx + cw])
        crop_png = _encode_rgb_png(crop_rgb, compress_level=1)
        fine_prompt = (
            "This is a 1:1 native-resolution zoomed crop centered on the target area.\n"
            f"{win_line}"
            f"Pinpoint the EXACT clickable target inside this crop: {desc!r}\n"
            "Return ONLY valid JSON:\n"
            '- {"found": true, "box_2d": [ymin, xmin, ymax, xmax], "element": "short name"}\n'
            '- {"found": false}\n'
            "Fit [ymin, xmin, ymax, xmax] (0..1000 within THIS zoomed image) tightly around the clickable button/icon center."
        )
        data2 = _call_gemini_box2d(
            client, types, crop_png, fine_prompt, thinking_budget=0
        )
        if data2 is not None:
            try:
                px2, py2 = _crop_box2d_to_physical_point(
                    data2["box_2d"],
                    int(cap_mon["left"]) + rx,
                    int(cap_mon["top"]) + ry,
                    cw,
                    ch,
                )
                matched_name2 = str(data2.get("element") or matched_name1).strip()[:160] or matched_name1
                return (px2, py2, matched_name2, "vision_coarse_fine")
            except ValueError as exc:
                logger.debug("Vision grounding pass 2 invalid box_2d for %r: %s", desc, exc)

    return (px1, py1, matched_name1, "vision")


def _vision_locate_element(
    target_desc: str, mon: Dict[str, Any]
) -> Optional[Tuple[int, int, str]]:
    """Locate a UI element on ``mon`` using 2-pass Coarse-to-Fine Gemini Flash ``box_2d``."""
    hit = _vision_locate_element_detailed(target_desc, mon)
    if hit is None:
        return None
    px, py, matched_name, _detail_method = hit
    return (px, py, matched_name)


def _focus_window_at_point(px: int, py: int) -> None:
    """Focus the top-level window under physical screen coordinates (px, py) cleanly."""
    try:
        root_hwnd = _get_root_window_at_point(px, py)
        if not root_hwnd:
            return
        fg_hwnd = int(_user32.GetForegroundWindow() or 0)
        if fg_hwnd == root_hwnd:
            return
        if _user32.IsIconic(root_hwnd):
            _user32.ShowWindow(root_hwnd, SW_RESTORE)
        cur_tid = int(_kernel32.GetCurrentThreadId())
        fore_tid = int(_user32.GetWindowThreadProcessId(fg_hwnd, None)) if fg_hwnd else 0
        attached = False
        if fore_tid and fore_tid != cur_tid:
            attached = bool(_user32.AttachThreadInput(cur_tid, fore_tid, True))
        try:
            _user32.SetForegroundWindow(root_hwnd)
            _user32.BringWindowToTop(root_hwnd)
        finally:
            if attached:
                _user32.AttachThreadInput(cur_tid, fore_tid, False)
        time.sleep(0.05)
    except Exception:
        pass


def _send_mouse_input(flags: int, dx: int = 0, dy: int = 0) -> None:
    inp = _INPUT()
    inp.type = INPUT_MOUSE
    inp.union.mi = _MOUSEINPUT(
        dx=int(dx),
        dy=int(dy),
        mouseData=0,
        dwFlags=int(flags),
        time=0,
        dwExtraInfo=0,
    )
    _user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))


def _perform_click(px: int, py: int, button: str = "left") -> None:
    """Focus target window, move cursor across virtual desktop via SendInput, settle hover, and click."""
    ensure_dpi_aware()
    px_i, py_i = int(px), int(py)
    _focus_window_at_point(px_i, py_i)

    vx = int(_user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
    vy = int(_user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
    vw = max(1, int(_user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)))
    vh = max(1, int(_user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)))
    norm_x = max(0, min(65535, int(round(((px_i - vx) * 65535.0) / max(1, vw - 1)))))
    norm_y = max(0, min(65535, int(round(((py_i - vy) * 65535.0) / max(1, vh - 1)))))

    _send_mouse_input(
        MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
        dx=norm_x,
        dy=norm_y,
    )
    _user32.SetCursorPos(px_i, py_i)
    # 1px relative wake + hover settle so hover-revealed controls (players, tabs, buttons) respond
    _send_mouse_input(MOUSEEVENTF_MOVE, dx=1, dy=0)
    time.sleep(0.015)
    _send_mouse_input(MOUSEEVENTF_MOVE, dx=-1, dy=0)
    _user32.SetCursorPos(px_i, py_i)
    time.sleep(0.085)

    btn = button.strip().lower()
    if btn == "right":
        _send_mouse_input(MOUSEEVENTF_RIGHTDOWN)
        time.sleep(0.03)
        _send_mouse_input(MOUSEEVENTF_RIGHTUP)
    elif btn == "double":
        _send_mouse_input(MOUSEEVENTF_LEFTDOWN)
        time.sleep(0.025)
        _send_mouse_input(MOUSEEVENTF_LEFTUP)
        time.sleep(0.055)
        _send_mouse_input(MOUSEEVENTF_LEFTDOWN)
        time.sleep(0.025)
        _send_mouse_input(MOUSEEVENTF_LEFTUP)
    else:
        _send_mouse_input(MOUSEEVENTF_LEFTDOWN)
        time.sleep(0.03)
        _send_mouse_input(MOUSEEVENTF_LEFTUP)


# ---------------------------------------------------------------------------
# Registered OpenJarvis Tools
# ---------------------------------------------------------------------------


def _resolve_monitor_for_app(app_name: str) -> Optional[Tuple[Dict[str, Any], str]]:
    """Find the desktop monitor hosting a visible window matching *app_name*."""
    clean = (app_name or "").strip()
    if not clean:
        return None
    try:
        from openjarvis.tools.windows_control import _find_matching_window

        match = _find_matching_window(clean)
    except Exception:
        match = None
    if match is None:
        return None
    hwnd, win_title = match
    monitors = get_monitors()
    if not monitors:
        return None
    try:
        hmon = _user32.MonitorFromWindow(int(hwnd), _MONITOR_DEFAULTTONEAREST)
        info = _MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
        if hmon and _user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcMonitor
            for m in monitors:
                if (
                    int(m["left"]) == int(r.left)
                    and int(m["top"]) == int(r.top)
                    and int(m["width"]) == int(r.right - r.left)
                    and int(m["height"]) == int(r.bottom - r.top)
                ):
                    return dict(m), win_title
    except Exception:
        pass
    return dict(monitors[0]), win_title


@ToolRegistry.register("see_screen")
class SeeScreenTool(BaseTool):
    """Capture a fresh screenshot of a Windows monitor for live visual inspection."""

    tool_id = "see_screen"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="see_screen",
            description=(
                "Captura uma imagem atualizada da tela do usuário (por aplicativo específico, "
                "monitor sob o mouse, principal ou secundário) para visualizar o que está aberto."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "monitor": {
                        "type": "string",
                        "enum": ["cursor", "primary", "secondary"],
                        "description": (
                            "Qual monitor capturar: 'cursor' (onde está o mouse, padrão), "
                            "'primary' (principal) ou 'secondary' (secundário)."
                        ),
                    },
                    "app": {
                        "type": "string",
                        "description": (
                            "Opcional: nome do aplicativo (ex.: 'antigravity', 'chrome', 'spotify') "
                            "para capturar automaticamente o monitor onde essa janela está aberta."
                        ),
                    },
                },
            },
            category="system",
        )

    def execute(self, **params: Any) -> ToolResult:
        monitor = str(params.get("monitor", "cursor") or "cursor").strip().lower()
        app_name = str(params.get("app", "") or "").strip()
        if monitor not in ("cursor", "primary", "secondary") and not monitor.isdigit():
            monitor = "cursor"

        app_note = ""
        if app_name:
            resolved = _resolve_monitor_for_app(app_name)
            if resolved is not None:
                target_mon, matched_win = resolved
                monitor = str(target_mon["index"])
                app_note = f" (janela '{matched_win}' localizada neste monitor)"
            else:
                app_note = f" (não encontrei janela aberta de '{app_name}'; capturei monitor '{monitor}')"

        try:
            png_bytes, meta = capture_screen_png(monitor=monitor)
            win_title = meta.get("active_window") or "Nenhuma janela identificada"
            kind = "principal" if meta.get("primary") else "secundário"
            content = (
                f"Tela capturada com sucesso — monitor #{meta['index']} ({kind}){app_note} "
                f"{meta['width']}x{meta['height']} em ({meta['left']}, {meta['top']}), "
                f"enviada em {meta['captured_width']}x{meta['captured_height']} "
                f"({len(png_bytes)} bytes). Janela ativa: \"{win_title}\"."
            )
            return ToolResult(
                tool_name="see_screen",
                content=content,
                success=True,
                metadata={"monitor": meta, "bytes": len(png_bytes), "app": app_name},
            )
        except Exception as exc:
            return ToolResult(
                tool_name="see_screen",
                content=f"Erro ao capturar a tela: {exc}",
                success=False,
            )


_VALID_SHAPE_TYPES = (
    "circle",
    "ring",
    "spotlight",
    "arrow",
    "line",
    "curve",
    "box",
    "underline",
    "check",
    "cross",
    "num",
    "text",
)
_VALID_DIAGRAM_KINDS = ("flow", "mindmap", "steps", "bars")
_VALID_DIAGRAM_POSITIONS = ("center", "right", "left", "top", "bottom")
_VALID_NODE_SHAPES = ("box", "round", "diamond")


def _normalize_shapes(raw_shapes: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw_shapes, list):
        return []
    clean_shapes: List[Dict[str, Any]] = []
    for item in raw_shapes:
        if not isinstance(item, dict):
            continue
        stype = str(item.get("type", "circle")).strip().lower()
        if stype not in _VALID_SHAPE_TYPES:
            stype = "circle"

        clean_points: List[List[float]] = []
        raw_pts = item.get("points")
        if isinstance(raw_pts, list):
            for pt in raw_pts:
                if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                    clean_points.append([_clamp_norm(pt[0], 500.0), _clamp_norm(pt[1], 500.0)])
                elif isinstance(pt, dict) and "x" in pt and "y" in pt:
                    clean_points.append([_clamp_norm(pt["x"], 500.0), _clamp_norm(pt["y"], 500.0)])

        default_x = clean_points[0][0] if clean_points else 500.0
        default_y = clean_points[0][1] if clean_points else 500.0

        shape: Dict[str, Any] = {
            "type": stype,
            "x": _clamp_norm(item.get("x"), default_x),
            "y": _clamp_norm(item.get("y"), default_y),
        }
        if "x2" in item and item["x2"] is not None:
            shape["x2"] = _clamp_norm(item["x2"], shape["x"])
        if "y2" in item and item["y2"] is not None:
            shape["y2"] = _clamp_norm(item["y2"], shape["y"])
        if "radius" in item and item["radius"] is not None:
            try:
                shape["radius"] = max(10.0, min(200.0, float(item["radius"])))
            except (TypeError, ValueError):
                shape["radius"] = 36.0
        if "n" in item and item["n"] is not None:
            try:
                shape["n"] = int(item["n"])
            except (TypeError, ValueError):
                pass
        if clean_points:
            shape["points"] = clean_points
        if item.get("label"):
            shape["label"] = str(item["label"]).strip()[:100]
        if item.get("color"):
            shape["color"] = str(item["color"]).strip()
        if item.get("target_text"):
            shape["target_text"] = str(item["target_text"]).strip()[:160]
        if item.get("target_label"):
            shape["target_label"] = str(item["target_label"]).strip()[:160]
        clean_shapes.append(shape)
    return clean_shapes


def _normalize_diagram(raw_diagram: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw_diagram, dict) or not raw_diagram:
        return None

    kind = str(raw_diagram.get("kind", "flow") or "flow").strip().lower()
    if kind == "card":
        kind = "steps"
    if kind not in _VALID_DIAGRAM_KINDS:
        kind = "flow"

    default_pos = "center" if kind in ("flow", "mindmap") else "right"
    position = str(raw_diagram.get("position", default_pos) or default_pos).strip().lower()
    if position not in _VALID_DIAGRAM_POSITIONS:
        position = default_pos

    title = str(raw_diagram.get("title", "") or "").strip()[:100]
    diagram: Dict[str, Any] = {
        "kind": kind,
        "title": title,
        "position": position,
    }

    if isinstance(raw_diagram.get("nodes"), list):
        nodes: List[Dict[str, Any]] = []
        for idx, node in enumerate(raw_diagram["nodes"]):
            if not isinstance(node, dict):
                continue
            nid = str(node.get("id", f"n{idx + 1}") or f"n{idx + 1}").strip()[:40]
            nlabel = str(node.get("label", nid) or nid).strip()[:80]
            nshape = str(node.get("shape", "box") or "box").strip().lower()
            if nshape not in _VALID_NODE_SHAPES:
                nshape = "box"
            clean_node: Dict[str, Any] = {"id": nid, "label": nlabel, "shape": nshape}
            if node.get("color"):
                clean_node["color"] = str(node["color"]).strip()
            nodes.append(clean_node)
        if nodes:
            diagram["nodes"] = nodes

    if isinstance(raw_diagram.get("edges"), list):
        edges: List[Dict[str, Any]] = []
        for edge in raw_diagram["edges"]:
            if not isinstance(edge, dict):
                continue
            src = str(edge.get("from") or edge.get("source") or "").strip()[:40]
            dst = str(edge.get("to") or edge.get("target") or "").strip()[:40]
            if not src or not dst:
                continue
            clean_edge: Dict[str, Any] = {"from": src, "to": dst}
            if edge.get("label"):
                clean_edge["label"] = str(edge["label"]).strip()[:60]
            edges.append(clean_edge)
        if edges:
            diagram["edges"] = edges

    center = str(raw_diagram.get("center", "") or "").strip()[:80]
    if center or kind == "mindmap":
        diagram["center"] = center or title or "Tema Central"

    if isinstance(raw_diagram.get("branches"), list):
        branches: List[Dict[str, Any]] = []
        for br in raw_diagram["branches"]:
            if not isinstance(br, dict):
                continue
            blabel = str(br.get("label", "") or "").strip()[:80]
            if not blabel:
                continue
            clean_br: Dict[str, Any] = {"label": blabel}
            if isinstance(br.get("items"), list):
                sub_items = [str(it).strip()[:80] for it in br["items"] if str(it).strip()]
                if sub_items:
                    clean_br["items"] = sub_items
            if br.get("color"):
                clean_br["color"] = str(br["color"]).strip()
            branches.append(clean_br)
        if branches:
            diagram["branches"] = branches

    if isinstance(raw_diagram.get("items"), list):
        items: List[str] = []
        for it in raw_diagram["items"]:
            if isinstance(it, dict):
                t = str(it.get("title", "")).strip()
                d = str(it.get("detail", "")).strip()
                combined = f"{t}: {d}" if (t and d) else (t or d)
                if combined:
                    items.append(combined[:140])
            else:
                s = str(it).strip()
                if s:
                    items.append(s[:140])
        if items:
            diagram["items"] = items

    if isinstance(raw_diagram.get("bars"), list):
        bars: List[Dict[str, Any]] = []
        for bar in raw_diagram["bars"]:
            if not isinstance(bar, dict):
                continue
            blabel = str(bar.get("label", "") or "").strip()[:60]
            if not blabel:
                continue
            try:
                val = float(bar.get("value", 0.0))
            except (TypeError, ValueError):
                val = 0.0
            clean_bar: Dict[str, Any] = {"label": blabel, "value": val}
            if bar.get("color"):
                clean_bar["color"] = str(bar["color"]).strip()
            bars.append(clean_bar)
        if bars:
            diagram["bars"] = bars

    return diagram


def _resolve_shape_target_box(
    target_text: str,
    target_label: str,
    mon: Dict[str, Any],
) -> Optional[Tuple[float, float, float, float]]:
    """Locate a UI element on *mon* via UIA + 2-pass Gemini Flash and return norm [x1, y1, x2, y2]."""
    query = (target_text or target_label or "").strip()
    if not query or not mon:
        return None
    w = max(1, int(mon.get("width") or 1920) - 1)
    h = max(1, int(mon.get("height") or 1080) - 1)
    left = int(mon.get("left") or 0)
    top = int(mon.get("top") or 0)

    px_hit: Optional[Tuple[int, int]] = None
    try:
        uia = _uia_find_element(target_text or target_label, mon)
        if uia is not None:
            px_hit = (int(uia[0]), int(uia[1]))
    except Exception:
        px_hit = None

    if px_hit is None:
        try:
            vis = _vision_locate_element_detailed(target_label or target_text, mon)
            if vis is not None:
                px_hit = (int(vis[0]), int(vis[1]))
        except Exception:
            px_hit = None

    if px_hit is None:
        return None

    cx_n = max(0.0, min(1000.0, ((px_hit[0] - left) / float(w)) * 1000.0))
    cy_n = max(0.0, min(1000.0, ((px_hit[1] - top) / float(h)) * 1000.0))
    half_w = 34.0
    half_h = 28.0
    return (
        max(0.0, cx_n - half_w),
        max(0.0, cy_n - half_h),
        min(1000.0, cx_n + half_w),
        min(1000.0, cy_n + half_h),
    )


def _apply_grounded_target_to_shapes(
    shapes: List[Dict[str, Any]],
    mon: Dict[str, Any],
) -> tuple[int, int]:
    """Resolve `target_text` / `target_label` on shapes to exact coordinates on *mon*."""
    requested = 0
    grounded = 0
    for shape in shapes:
        t_text = str(shape.pop("target_text", "") or "").strip()
        t_label = str(shape.pop("target_label", "") or "").strip()
        if not t_text and not t_label:
            continue
        requested += 1
        box = _resolve_shape_target_box(t_text, t_label, mon)
        if box is None:
            continue
        grounded += 1
        x1, y1, x2, y2 = box
        cx = (x1 + x2) * 0.5
        cy = (y1 + y2) * 0.5
        stype = str(shape.get("type", "circle")).lower()
        if stype in ("spotlight", "circle", "ring"):
            shape["x"] = cx
            shape["y"] = cy
            if "radius" not in shape:
                half_diag = math.hypot((x2 - x1) * 0.5, (y2 - y1) * 0.5)
                shape["radius"] = max(32.0, min(180.0, half_diag + 16.0))
        elif stype == "box":
            shape["x"] = x1
            shape["y"] = y1
            shape["x2"] = x2
            shape["y2"] = y2
        elif stype == "underline":
            shape["x"] = x1
            shape["y"] = min(1000.0, y2 + 4.0)
            shape["x2"] = x2
            shape["y2"] = min(1000.0, y2 + 4.0)
        elif stype == "arrow":
            tail_dx = -85.0 if cx > 140.0 else 85.0
            tail_dy = -65.0 if cy > 110.0 else 65.0
            shape["x"] = max(0.0, min(1000.0, cx + tail_dx))
            shape["y"] = max(0.0, min(1000.0, cy + tail_dy))
            shape["x2"] = cx
            shape["y2"] = cy
        else:
            shape["x"] = cx
            shape["y"] = cy
    return requested, grounded


@ToolRegistry.register("draw_on_screen")
class DrawOnScreenTool(BaseTool):
    """Draw Tony Stark HUD marks and rich structured diagrams on the screen."""

    tool_id = "draw_on_screen"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="draw_on_screen",
            description=(
                "Desenha anotações transparentes estilo HUD do Homem de Ferro ou diagramas "
                "estruturados (fluxogramas, mapas mentais, listas de passos, gráficos de barras) "
                "diretamente sobre a tela do usuário, ou limpa os desenhos existentes."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["draw", "diagram", "clear"],
                        "description": (
                            "'draw' para marcações HUD na tela (padrão), 'diagram' para renderizar "
                            "um diagrama estruturado (flow, mindmap, steps, bars), ou 'clear' para limpar."
                        ),
                    },
                    "append": {
                        "type": "boolean",
                        "description": (
                            "Se true, adiciona novas marcações sem apagar desenhos anteriores (padrão false)."
                        ),
                    },
                    "monitor": {
                        "type": "string",
                        "enum": ["last", "cursor", "primary", "secondary"],
                        "description": (
                            "Monitor alvo: 'last' usa o último monitor capturado (padrão), "
                            "'cursor', 'primary' ou 'secondary'."
                        ),
                    },
                    "duration": {
                        "type": "number",
                        "description": (
                            "Duração em segundos antes de limpar (0 = permanece na tela até action='clear'; "
                            "padrão 12.0 para marcações e 30.0 para diagramas; máximo 120.0)."
                        ),
                    },
                    "shapes": {
                        "type": "array",
                        "description": "Marcações HUD a desenhar usando coordenadas normalizadas 0..1000.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "type": {
                                    "type": "string",
                                    "enum": [
                                        "circle",
                                        "ring",
                                        "spotlight",
                                        "arrow",
                                        "line",
                                        "curve",
                                        "box",
                                        "underline",
                                        "check",
                                        "cross",
                                        "num",
                                        "text",
                                    ],
                                    "description": "Tipo da marcação HUD ('spotlight' escurece o resto da tela e destaca o alvo).",
                                },
                                "x": {
                                    "type": "number",
                                    "description": "Coordenada X normalizada (0..1000).",
                                },
                                "y": {
                                    "type": "number",
                                    "description": "Coordenada Y normalizada (0..1000).",
                                },
                                "x2": {
                                    "type": "number",
                                    "description": "Coordenada X final (0..1000) para arrow/line/box/underline/spotlight.",
                                },
                                "y2": {
                                    "type": "number",
                                    "description": "Coordenada Y final (0..1000) para arrow/line/box/underline/spotlight.",
                                },
                                "radius": {
                                    "type": "number",
                                    "description": "Raio (10..200) para circle/ring.",
                                },
                                "n": {
                                    "type": "integer",
                                    "description": "Número inteiro para o marcador 'num'.",
                                },
                                "points": {
                                    "type": "array",
                                    "description": "Lista de pares [x, y] (0..1000) para 'curve' ou 'line'.",
                                    "items": {
                                        "type": "array",
                                        "items": {
                                            "type": "number",
                                        },
                                    },
                                },
                                "label": {
                                    "type": "string",
                                    "description": "Rótulo curto opcional.",
                                },
                                "target_text": {
                                    "type": "string",
                                    "description": (
                                        "Texto/nome do elemento real na tela (ex.: 'Microsoft Edge', 'Enviar', "
                                        "'logo do Chrome') para posicionar a marcação/spotlight com precisão automática."
                                    ),
                                },
                                "target_label": {
                                    "type": "string",
                                    "description": "Descrição visual do elemento alvo na tela (usado quando for ícone sem texto).",
                                },
                                "color": {
                                    "type": "string",
                                    "description": "Cor hex opcional (ex: '#22d3ee' ciano ou '#ffb020' âmbar).",
                                },
                            },
                            "required": ["type"],
                        },
                    },
                    "diagram": {
                        "type": "object",
                        "description": (
                            "Diagrama estruturado para action='diagram' (ou junto com shapes): "
                            "flow (fluxograma), mindmap (mapa mental), steps (passos numerados) ou bars (gráfico de barras)."
                        ),
                        "properties": {
                            "kind": {
                                "type": "string",
                                "enum": ["flow", "mindmap", "steps", "bars"],
                                "description": "Tipo do diagrama.",
                            },
                            "title": {
                                "type": "string",
                                "description": "Título do diagrama.",
                            },
                            "position": {
                                "type": "string",
                                "enum": ["center", "right", "left", "top", "bottom"],
                                "description": (
                                    "Posição na tela (padrão 'center' para flow/mindmap, 'right' para steps/bars)."
                                ),
                            },
                            "nodes": {
                                "type": "array",
                                "description": "Nós do fluxograma (para kind='flow').",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "id": {
                                            "type": "string",
                                            "description": "Identificador único do nó.",
                                        },
                                        "label": {
                                            "type": "string",
                                            "description": "Texto exibido no nó.",
                                        },
                                        "shape": {
                                            "type": "string",
                                            "enum": ["box", "round", "diamond"],
                                            "description": "Formato do nó (padrão 'box').",
                                        },
                                        "color": {
                                            "type": "string",
                                            "description": "Cor hex opcional do nó.",
                                        },
                                    },
                                    "required": ["id", "label"],
                                },
                            },
                            "edges": {
                                "type": "array",
                                "description": "Conexões entre nós do fluxograma (para kind='flow').",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "from": {
                                            "type": "string",
                                            "description": "ID do nó de origem.",
                                        },
                                        "to": {
                                            "type": "string",
                                            "description": "ID do nó de destino.",
                                        },
                                        "label": {
                                            "type": "string",
                                            "description": "Rótulo opcional da seta.",
                                        },
                                    },
                                    "required": ["from", "to"],
                                },
                            },
                            "center": {
                                "type": "string",
                                "description": "Nó central do mapa mental (para kind='mindmap').",
                            },
                            "branches": {
                                "type": "array",
                                "description": "Ramos do mapa mental (para kind='mindmap').",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "label": {
                                            "type": "string",
                                            "description": "Nome do ramo principal.",
                                        },
                                        "items": {
                                            "type": "array",
                                            "description": "Subitens opcionais do ramo.",
                                            "items": {
                                                "type": "string",
                                            },
                                        },
                                        "color": {
                                            "type": "string",
                                            "description": "Cor hex opcional do ramo.",
                                        },
                                    },
                                    "required": ["label"],
                                },
                            },
                            "items": {
                                "type": "array",
                                "description": "Lista de passos ou pontos (para kind='steps').",
                                "items": {
                                    "type": "string",
                                },
                            },
                            "bars": {
                                "type": "array",
                                "description": "Barras de dados (para kind='bars').",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "label": {
                                            "type": "string",
                                            "description": "Rótulo da barra.",
                                        },
                                        "value": {
                                            "type": "number",
                                            "description": "Valor numérico da barra.",
                                        },
                                        "color": {
                                            "type": "string",
                                            "description": "Cor hex opcional da barra.",
                                        },
                                    },
                                    "required": ["label", "value"],
                                },
                            },
                        },
                        "required": ["kind", "title"],
                    },
                },
            },
            category="system",
        )

    def execute(self, **params: Any) -> ToolResult:
        action = str(params.get("action", "draw") or "draw").strip().lower()
        monitor_sel = str(params.get("monitor", "last") or "last").strip().lower()
        append = _parse_bool_strict(params.get("append", False))

        if action == "clear":
            clients = _broadcast_overlay({"action": "clear", "ts": time.time()})
            return ToolResult(
                tool_name="draw_on_screen",
                content="Desenhos na tela limpos.",
                success=True,
                metadata={"action": "clear", "overlay_clients": clients},
            )

        clean_shapes = _normalize_shapes(params.get("shapes"))
        clean_diagram = _normalize_diagram(params.get("diagram"))
        is_diagram = action == "diagram" or clean_diagram is not None

        if not clean_shapes and clean_diagram is None:
            return ToolResult(
                tool_name="draw_on_screen",
                content=(
                    "Informe 'shapes' ou 'diagram' para desenhar na tela, "
                    "ou use action='clear' para limpar."
                ),
                success=False,
            )

        raw_duration = params.get("duration")
        default_dur = 30.0 if is_diagram else 12.0
        if raw_duration is None:
            duration = default_dur
        else:
            try:
                duration = float(raw_duration)
            except (TypeError, ValueError):
                duration = default_dur
        if duration <= 0.0:
            duration = 0.0
        else:
            duration = max(0.5, min(120.0, duration))

        mon = select_monitor(monitor_sel)
        req_targets, grounded_targets = _apply_grounded_target_to_shapes(clean_shapes, mon)
        effective_action = "diagram" if clean_diagram is not None else "draw"
        payload: Dict[str, Any] = {
            "action": effective_action,
            "append": append,
            "monitor": {
                "index": mon["index"],
                "left": mon["left"],
                "top": mon["top"],
                "width": mon["width"],
                "height": mon["height"],
            },
            "duration": duration,
            "shapes": clean_shapes,
            "ts": time.time(),
        }
        if clean_diagram is not None:
            payload["diagram"] = clean_diagram

        clients = _broadcast_overlay(payload)
        dur_text = "até ser limpo" if duration == 0.0 else f"por {duration:.1f}s"
        ground_note = ""
        if req_targets > 0:
            ground_note = (
                f" ({grounded_targets}/{req_targets} alvos posicionados com precisão na tela)"
            )
        if clean_diagram is not None:
            title_part = f" '{clean_diagram['title']}'" if clean_diagram.get("title") else ""
            msg = (
                f"Desenhei o diagrama ({clean_diagram['kind']}){title_part} no monitor "
                f"#{mon['index']} ({dur_text})."
            )
        else:
            msg = (
                f"Desenhei {len(clean_shapes)} elemento(s) HUD no monitor "
                f"#{mon['index']}{ground_note} ({dur_text})."
            )

        return ToolResult(
            tool_name="draw_on_screen",
            content=msg,
            success=True,
            metadata={
                "action": effective_action,
                "append": append,
                "duration": duration,
                "monitor": payload["monitor"],
                "shape_count": len(clean_shapes),
                "has_diagram": clean_diagram is not None,
                "diagram": clean_diagram,
                "overlay_clients": clients,
                "grounded": grounded_targets == req_targets,
                "grounded_targets": grounded_targets,
                "requested_targets": req_targets,
            },
        )


_DEICTIC_CIRCLE_HINTS = (
    "aqui",
    "circul",
    "nisso",
    "nesse",
    "neste",
    "marcad",
    "apont",
)

_DEICTIC_NOISE_WORDS = frozenset(
    {
        "aqui",
        "ali",
        "ai",
        "aí",
        "nisso",
        "nesse",
        "nessa",
        "neste",
        "nesta",
        "isso",
        "elemento",
        "na",
        "tela",
        "area",
        "área",
        "regiao",
        "região",
        "circulo",
        "círculo",
        "circulado",
        "circulada",
        "circulei",
        "marcado",
        "marcada",
        "apontado",
        "apontada",
        "item",
        "algo",
        "botao",
        "botão",
        "o",
        "a",
        "que",
        "eu",
    }
)


def _is_purely_deictic_query(query: str) -> bool:
    tokens = [tok.strip(".,:;!?\"'()[]{}") for tok in query.lower().split()]
    meaningful = [tok for tok in tokens if tok and tok not in _DEICTIC_NOISE_WORDS]
    return len(meaningful) == 0


def _describe_click_method(
    method: str, matched_name: Optional[str], nx: float, ny: float
) -> str:
    if method == "uia" and matched_name:
        return f"via Windows UI Automation ('{matched_name}')"
    if method == "vision_coarse_fine" and matched_name:
        return f"via localização visual 2-pass ('{matched_name}')"
    if method == "vision_circle" and matched_name:
        return f"via área circulada ('{matched_name}')"
    if method == "circle_center":
        return "no centro da área circulada pelo usuário"
    if method == "vision" and matched_name:
        return f"via localização visual ('{matched_name}')"
    return f"posição {nx:.0f}, {ny:.0f}"


@ToolRegistry.register("click_screen")
class ClickScreenTool(BaseTool):
    """Multi-monitor Win32 screen clicking with UI Automation exact lookup, 2-pass Coarse-to-Fine Gemini Flash box_2d visual grounding, Circle-to-Click support, coords fallback, and risky-action confirmation gate."""

    tool_id = "click_screen"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="click_screen",
            description=(
                "Clica com precisão em um elemento da tela usando busca em camadas: "
                "(0) região circulada recentemente com Ctrl+Alt se use_circled_area=true, "
                "(1) Windows UI Automation no pixel exato (botões, abas, links, campos, barra de tarefas), "
                "(2) visão computacional 2-pass (coarse-to-fine 1:1 nativo) Gemini Flash com bounding box exata, e "
                "(3) fallback de coordenadas (x, y) somente se ambos falharem. "
                "SEMPRE preencha 'target_text' com o texto visível do elemento e/ou uma descrição "
                "clara em 'label' (ex.: 'botão Curtidas', 'ícone de engrenagem no topo direito', "
                "'vídeo do Matuê'). Para elementos normais, use risky=false (padrão) para clicar "
                "imediatamente com pulso visual ciano. SOMENTE para ações destrutivas ou irreversíveis "
                "(excluir arquivos, enviar mensagens/e-mails, comprar/pagar, fechar sem salvar), passe "
                "risky=true e confirmed=false primeiro para destacar em âmbar e pedir confirmação; "
                "após o usuário confirmar, chame novamente com risky=true e confirmed=true."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "target_text": {
                        "type": "string",
                        "description": (
                            "Texto visível exato do botão, aba, link, campo ou item na tela "
                            "(usado em Windows UI Automation e na localização visual exata)."
                        ),
                    },
                    "label": {
                        "type": "string",
                        "description": (
                            "Descrição clara do botão, ícone ou elemento que será clicado "
                            "(ex.: 'botão Curtidas', 'ícone de engrenagem no topo direito')."
                        ),
                    },
                    "use_circled_area": {
                        "type": "boolean",
                        "description": (
                            "Use true quando o usuário circulou uma área na tela com Ctrl+Alt "
                            "e pediu para clicar ali."
                        ),
                    },
                    "x": {
                        "type": "number",
                        "description": (
                            "Coordenada horizontal normalizada opcional (0..1000) usada apenas "
                            "como último fallback se UI Automation e localização visual falharem."
                        ),
                    },
                    "y": {
                        "type": "number",
                        "description": (
                            "Coordenada vertical normalizada opcional (0..1000) usada apenas "
                            "como último fallback se UI Automation e localização visual falharem."
                        ),
                    },
                    "button": {
                        "type": "string",
                        "enum": ["left", "double", "right"],
                        "description": "Tipo de clique: 'left' (padrão), 'double' ou 'right'.",
                    },
                    "risky": {
                        "type": "boolean",
                        "description": (
                            "False (padrão) para cliques normais imediatos. Use true APENAS para "
                            "ações destrutivas/irreversíveis que exigem confirmação prévia."
                        ),
                    },
                    "confirmed": {
                        "type": "boolean",
                        "description": (
                            "Usado com risky=true: deixe false para destacar em âmbar e pedir confirmação; "
                            "use true SOMENTE após o usuário confirmar em voz alta."
                        ),
                    },
                },
                "required": ["label"],
            },
            category="system",
        )

    def execute(self, **params: Any) -> ToolResult:
        raw_target = str(params.get("target_text", "") or "").strip()[:160]
        raw_label = str(params.get("label", "") or "").strip()[:80]
        label = raw_label or raw_target or "elemento na tela"
        opt_x = _parse_optional_norm(params.get("x"))
        opt_y = _parse_optional_norm(params.get("y"))
        button = str(params.get("button", "left") or "left").strip().lower()
        if button not in ("left", "double", "right"):
            button = "left"
        risky = _parse_bool_strict(params.get("risky", False))
        confirmed = _parse_bool_strict(params.get("confirmed", False))

        active_circle = get_active_circle_region(max_age_s=25.0)
        combined_hint = f"{raw_target} {raw_label}".lower()
        use_circled = _parse_bool_strict(params.get("use_circled_area", False)) or (
            active_circle is not None
            and any(tok in combined_hint for tok in _DEICTIC_CIRCLE_HINTS)
        )

        # Resolve target monitor: circled monitor takes precedence when clicking circled region,
        # otherwise use recently captured monitor (< 20s) or cursor monitor.
        if active_circle is not None and use_circled and isinstance(active_circle[0].get("monitor"), dict):
            mon = dict(active_circle[0]["monitor"])
        else:
            _last_png, last_meta = get_last_capture()
            has_recent_capture = False
            if isinstance(last_meta, dict):
                try:
                    cap_ts = float(last_meta.get("ts", 0.0))
                    has_recent_capture = cap_ts > 0.0 and (time.time() - cap_ts) < 20.0
                except (TypeError, ValueError):
                    has_recent_capture = False
            mon = select_monitor("last" if has_recent_capture else "cursor")

        mon_payload = {
            "index": int(mon.get("index", 0)),
            "left": int(mon["left"]),
            "top": int(mon["top"]),
            "width": max(1, int(mon["width"])),
            "height": max(1, int(mon["height"])),
        }

        method = ""
        matched_name: Optional[str] = None
        px: Optional[int] = None
        py: Optional[int] = None
        nx: Optional[float] = None
        ny: Optional[float] = None

        lookup_query = raw_target or raw_label
        vision_query = (
            f"{raw_label} (texto visível: '{raw_target}')"
            if (raw_label and raw_target and raw_label.lower() != raw_target.lower())
            else lookup_query
        )

        # Stage 0: Active Hold & Circle fast-track (circle center or 1:1 visual pinpoint inside circle)
        if active_circle is not None and use_circled:
            crect, cpng = active_circle
            if cpng is not None and lookup_query and not _is_purely_deictic_query(lookup_query):
                circle_hit = _vision_locate_element_detailed(
                    vision_query,
                    mon,
                    circle_region=active_circle,
                )
                if circle_hit is not None:
                    px, py, matched_name, method = circle_hit
            if px is None or py is None:
                px = int(crect.get("circle_cx", int(crect["left"]) + int(crect["width"]) // 2))
                py = int(crect.get("circle_cy", int(crect["top"]) + int(crect["height"]) // 2))
                matched_name = matched_name or raw_label or "área circulada"
                method = "circle_center"
            nx = _clamp_norm(
                ((px - mon_payload["left"]) * 1000.0) / max(1, mon_payload["width"] - 1),
                500.0,
            )
            ny = _clamp_norm(
                ((py - mon_payload["top"]) * 1000.0) / max(1, mon_payload["height"] - 1),
                500.0,
            )

        # Stage 1: Pixel-perfect Windows UI Automation lookup (fastest & exact to 1px).
        if (px is None or py is None) and lookup_query:
            uia_hit = _find_ui_element_center(lookup_query, mon)
            if uia_hit is not None:
                px, py, matched_name = uia_hit
                nx = _clamp_norm(
                    ((px - mon_payload["left"]) * 1000.0) / max(1, mon_payload["width"] - 1),
                    500.0,
                )
                ny = _clamp_norm(
                    ((py - mon_payload["top"]) * 1000.0) / max(1, mon_payload["height"] - 1),
                    500.0,
                )
                method = "uia"

        # Stage 2: Dedicated 2-Pass Coarse-to-Fine Gemini Flash box_2d visual grounding.
        if (px is None or py is None or nx is None or ny is None) and vision_query:
            vision_hit = _vision_locate_element_detailed(vision_query, mon)
            if vision_hit is not None:
                px, py, matched_name, method = vision_hit
                nx = _clamp_norm(
                    ((px - mon_payload["left"]) * 1000.0) / max(1, mon_payload["width"] - 1),
                    500.0,
                )
                ny = _clamp_norm(
                    ((py - mon_payload["top"]) * 1000.0) / max(1, mon_payload["height"] - 1),
                    500.0,
                )

        # Stage 3: Passed normalized (x, y) fallback ONLY if UIA and Vision Grounding failed.
        if px is None or py is None or nx is None or ny is None:
            if opt_x is not None and opt_y is not None:
                nx = opt_x
                ny = opt_y
                px = int(round(mon_payload["left"] + (nx / 1000.0) * max(1, mon_payload["width"] - 1)))
                py = int(round(mon_payload["top"] + (ny / 1000.0) * max(1, mon_payload["height"] - 1)))
                method = "coords"
            else:
                return ToolResult(
                    tool_name="click_screen",
                    content=(
                        f"Não encontrei o elemento '{lookup_query or label}' via Windows UI "
                        "Automation nem por localização visual dedicada, e nenhuma coordenada "
                        "válida (x, y entre 0 e 1000) foi fornecida. Chame see_screen para ver "
                        "a tela atualizada e tente novamente informando o target_text exato ou "
                        "uma descrição visual clara em label."
                    ),
                    success=False,
                    metadata={
                        "risky": risky,
                        "confirmed": confirmed,
                        "clicked": False,
                        "method": "none",
                        "target_text": raw_target,
                        "label": label,
                        "monitor": mon_payload,
                    },
                )

        via_txt = _describe_click_method(method, matched_name, nx, ny)

        if risky and not confirmed:
            # CRITICAL SAFETY: NEVER click when risky=True and confirmed=False!
            tail_x = nx + 95.0 if nx < 500.0 else nx - 95.0
            tail_y = ny + 85.0 if ny < 500.0 else ny - 85.0
            tail_x = max(15.0, min(985.0, tail_x))
            tail_y = max(15.0, min(985.0, tail_y))

            highlight_payload = {
                "action": "draw",
                "append": False,
                "monitor": mon_payload,
                "duration": 12.0,
                "shapes": [
                    {
                        "type": "circle",
                        "x": nx,
                        "y": ny,
                        "radius": 34.0,
                        "color": "#ffb020",
                        "label": f"CONFIRMAR CLIQUE: {matched_name or label}",
                    },
                    {
                        "type": "arrow",
                        "x": tail_x,
                        "y": tail_y,
                        "x2": nx,
                        "y2": ny,
                        "color": "#ffb020",
                    },
                ],
                "ts": time.time(),
            }
            clients = _broadcast_overlay(highlight_payload)
            return ToolResult(
                tool_name="click_screen",
                content=(
                    f"Destaquei '{label}' em âmbar na tela ({via_txt}). "
                    "NENHUM clique foi executado ainda por se tratar de uma ação arriscada. "
                    "Pergunte ao usuário em voz alta se ele confirma o clique neste elemento "
                    "antes de chamar click_screen novamente com risky=true e confirmed=true."
                ),
                success=True,
                metadata={
                    "risky": True,
                    "confirmed": False,
                    "clicked": False,
                    "method": method,
                    "matched_name": matched_name,
                    "target_text": raw_target,
                    "px": px,
                    "py": py,
                    "x": nx,
                    "y": ny,
                    "label": label,
                    "button": button,
                    "monitor": mon_payload,
                    "overlay_clients": clients,
                },
            )

        # Immediate click (risky=False) or explicitly confirmed risky click (confirmed=True).
        try:
            pulse_payload = {
                "action": "draw",
                "append": True,
                "duration": 0.9,
                "monitor": mon_payload,
                "shapes": [
                    {
                        "type": "click_pulse",
                        "x": nx,
                        "y": ny,
                        "label": matched_name or label,
                        "color": "#22d3ee",
                    }
                ],
                "ts": time.time(),
            }
            _broadcast_overlay(pulse_payload)
            _perform_click(px, py, button=button)
            btn_pt = {
                "left": "clique esquerdo",
                "double": "duplo clique",
                "right": "clique direito",
            }[button]
            msg = (
                f"Executei {btn_pt} em '{matched_name or label}' {via_txt} "
                f"nas coordenadas exatas ({px}, {py})."
            )
            return ToolResult(
                tool_name="click_screen",
                content=msg,
                success=True,
                metadata={
                    "risky": risky,
                    "confirmed": confirmed,
                    "clicked": True,
                    "method": method,
                    "matched_name": matched_name,
                    "target_text": raw_target,
                    "px": px,
                    "py": py,
                    "x": nx,
                    "y": ny,
                    "label": label,
                    "button": button,
                    "monitor": mon_payload,
                },
            )
        except Exception as exc:
            return ToolResult(
                tool_name="click_screen",
                content=f"Erro ao executar clique em '{label}': {exc}",
                success=False,
            )


__all__ = [
    "ensure_dpi_aware",
    "get_monitors",
    "get_cursor_pos",
    "get_active_window_title",
    "select_monitor",
    "capture_screen_rgb",
    "capture_region_png",
    "capture_screen_png",
    "get_last_capture",
    "set_active_circle_region",
    "get_active_circle_region",
    "clear_active_circle_region",
    "_box2d_to_monitor_point",
    "_crop_box2d_to_physical_point",
    "_compute_zoom_crop_rect",
    "SeeScreenTool",
    "DrawOnScreenTool",
    "ClickScreenTool",
]
