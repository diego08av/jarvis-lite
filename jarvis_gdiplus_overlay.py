"""Cinema-grade 60 FPS per-pixel alpha Win32 Layered + GDI+ overlay & ink detector.

Provides true 32-bit premultiplied ARGB offscreen surfaces (`PixelFormat32bppPARGB`)
presented directly via Win32 ``UpdateLayeredWindow`` (`AC_SRC_ALPHA`) with
``WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW``
and ``WDA_EXCLUDEFROMCAPTURE``. Zero external dependencies beyond Windows GDI+ and NumPy.

Also implements the pure Python port of ``EricTechPro/jarvis/ink.rs`` loop closure
detection (``InkCircleDetector``) and 1:1 cropped RGB ink rendering.
"""

from __future__ import annotations

import atexit
import ctypes
import ctypes.wintypes as wintypes
import math
import threading
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

# ---------------------------------------------------------------------------
# Color helpers
# ---------------------------------------------------------------------------

_NAMED_COLORS: Dict[str, str] = {
    "cyan": "#22d3ee",
    "amber": "#ffb020",
    "gold": "#ffb020",
    "orange": "#fb923c",
    "red": "#f87171",
    "green": "#34d399",
    "emerald": "#34d399",
    "blue": "#38bdf8",
    "purple": "#a78bfa",
    "violet": "#a78bfa",
    "pink": "#fb7185",
    "yellow": "#facc15",
    "white": "#f8fafc",
}


def argb(a: int, r: int, g: int, b: int) -> int:
    """Pack 0..255 components into a 32-bit GDI+ ARGB unsigned int."""
    return (
        ((int(a) & 0xFF) << 24)
        | ((int(r) & 0xFF) << 16)
        | ((int(g) & 0xFF) << 8)
        | (int(b) & 0xFF)
    )


def hex_to_argb(hex_color: Any, alpha: int = 255) -> int:
    """Parse '#RRGGBB', '#RGB', or named color into 32-bit GDI+ ARGB."""
    a = max(0, min(255, int(alpha)))
    if not isinstance(hex_color, str) or not hex_color.strip():
        return argb(a, 34, 211, 238)
    raw = hex_color.strip().lower()
    raw = _NAMED_COLORS.get(raw, raw)
    c = raw.lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    if len(c) == 6:
        try:
            r = int(c[0:2], 16)
            g = int(c[2:4], 16)
            b = int(c[4:6], 16)
            return argb(a, r, g, b)
        except ValueError:
            pass
    if len(c) == 8:
        try:
            # #AARRGGBB
            parsed_a = int(c[0:2], 16)
            r = int(c[2:4], 16)
            g = int(c[4:6], 16)
            b = int(c[6:8], 16)
            eff_a = (parsed_a * a) // 255
            return argb(eff_a, r, g, b)
        except ValueError:
            pass
    return argb(a, 34, 211, 238)


# ---------------------------------------------------------------------------
# Strict 64-bit Win32 + GDI+ ctypes bindings
# ---------------------------------------------------------------------------

PIXEL_FORMAT_32BPP_PARGB = 0x000E200B
UNIT_PIXEL = 2
UNIT_POINT = 3
SMOOTHING_MODE_ANTIALIAS = 4
TEXT_RENDERING_ANTIALIAS = 4
PIXEL_OFFSET_HIGH_QUALITY = 2
LINE_CAP_ROUND = 2
LINE_JOIN_ROUND = 2
DASH_STYLE_SOLID = 0
DASH_STYLE_DASH = 1
COMBINE_MODE_EXCLUDE = 4
FILL_MODE_ALTERNATE = 0

FONT_STYLE_REGULAR = 0
FONT_STYLE_BOLD = 1

STRING_ALIGN_NEAR = 0
STRING_ALIGN_CENTER = 1
STRING_ALIGN_FAR = 2

WS_POPUP = 0x80000000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011

HWND_TOPMOST = ctypes.c_void_p(-1)
SW_SHOWNOACTIVATE = 4
SW_HIDE = 0
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040

BI_RGB = 0
DIB_RGB_COLORS = 0
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
ULW_ALPHA = 0x00000002


class _GdiplusStartupInput(ctypes.Structure):
    _fields_ = [
        ("GdiplusVersion", ctypes.c_uint32),
        ("DebugEventCallback", ctypes.c_void_p),
        ("SuppressBackgroundThread", ctypes.c_int),
        ("SuppressExternalCodecs", ctypes.c_int),
    ]


class _PointF(ctypes.Structure):
    _fields_ = [("X", ctypes.c_float), ("Y", ctypes.c_float)]


class _RectF(ctypes.Structure):
    _fields_ = [
        ("X", ctypes.c_float),
        ("Y", ctypes.c_float),
        ("Width", ctypes.c_float),
        ("Height", ctypes.c_float),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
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


_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_gdiplus = ctypes.WinDLL("gdiplus", use_last_error=True)

_c_void_p = ctypes.c_void_p
_c_int = ctypes.c_int
_c_uint32 = ctypes.c_uint32
_c_float = ctypes.c_float

# User32 prototypes
_user32.GetDC.argtypes = [_c_void_p]
_user32.GetDC.restype = _c_void_p
_user32.ReleaseDC.argtypes = [_c_void_p, _c_void_p]
_user32.ReleaseDC.restype = _c_int
_user32.CreateWindowExW.argtypes = [
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    _c_int,
    _c_int,
    _c_int,
    _c_int,
    _c_void_p,
    _c_void_p,
    _c_void_p,
    _c_void_p,
]
_user32.CreateWindowExW.restype = _c_void_p
_user32.DestroyWindow.argtypes = [_c_void_p]
_user32.DestroyWindow.restype = wintypes.BOOL
_user32.ShowWindow.argtypes = [_c_void_p, _c_int]
_user32.ShowWindow.restype = wintypes.BOOL
_user32.SetWindowPos.argtypes = [
    _c_void_p,
    _c_void_p,
    _c_int,
    _c_int,
    _c_int,
    _c_int,
    wintypes.UINT,
]
_user32.SetWindowPos.restype = wintypes.BOOL
_user32.UpdateLayeredWindow.argtypes = [
    _c_void_p,
    _c_void_p,
    ctypes.POINTER(_POINT),
    ctypes.POINTER(_SIZE),
    _c_void_p,
    ctypes.POINTER(_POINT),
    wintypes.DWORD,
    ctypes.POINTER(_BLENDFUNCTION),
    wintypes.DWORD,
]
_user32.UpdateLayeredWindow.restype = wintypes.BOOL
try:
    _user32.SetWindowDisplayAffinity.argtypes = [_c_void_p, wintypes.DWORD]
    _user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
except AttributeError:
    pass

_kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
_kernel32.GetModuleHandleW.restype = _c_void_p

# GDI32 prototypes
_gdi32.CreateCompatibleDC.argtypes = [_c_void_p]
_gdi32.CreateCompatibleDC.restype = _c_void_p
_gdi32.DeleteDC.argtypes = [_c_void_p]
_gdi32.DeleteDC.restype = wintypes.BOOL
_gdi32.CreateDIBSection.argtypes = [
    _c_void_p,
    _c_void_p,
    wintypes.UINT,
    ctypes.POINTER(_c_void_p),
    _c_void_p,
    wintypes.DWORD,
]
_gdi32.CreateDIBSection.restype = _c_void_p
_gdi32.SelectObject.argtypes = [_c_void_p, _c_void_p]
_gdi32.SelectObject.restype = _c_void_p
_gdi32.DeleteObject.argtypes = [_c_void_p]
_gdi32.DeleteObject.restype = wintypes.BOOL

# GDI+ prototypes
_gdiplus.GdiplusStartup.argtypes = [
    ctypes.POINTER(_c_void_p),
    ctypes.POINTER(_GdiplusStartupInput),
    _c_void_p,
]
_gdiplus.GdiplusStartup.restype = _c_int
_gdiplus.GdiplusShutdown.argtypes = [_c_void_p]
_gdiplus.GdiplusShutdown.restype = None

_gdiplus.GdipCreateBitmapFromScan0.argtypes = [
    _c_int,
    _c_int,
    _c_int,
    _c_int,
    _c_void_p,
    ctypes.POINTER(_c_void_p),
]
_gdiplus.GdipCreateBitmapFromScan0.restype = _c_int
_gdiplus.GdipDisposeImage.argtypes = [_c_void_p]
_gdiplus.GdipDisposeImage.restype = _c_int
_gdiplus.GdipGetImageGraphicsContext.argtypes = [_c_void_p, ctypes.POINTER(_c_void_p)]
_gdiplus.GdipGetImageGraphicsContext.restype = _c_int
_gdiplus.GdipDeleteGraphics.argtypes = [_c_void_p]
_gdiplus.GdipDeleteGraphics.restype = _c_int
_gdiplus.GdipGraphicsClear.argtypes = [_c_void_p, _c_uint32]
_gdiplus.GdipGraphicsClear.restype = _c_int
_gdiplus.GdipSetSmoothingMode.argtypes = [_c_void_p, _c_int]
_gdiplus.GdipSetSmoothingMode.restype = _c_int
_gdiplus.GdipSetTextRenderingHint.argtypes = [_c_void_p, _c_int]
_gdiplus.GdipSetTextRenderingHint.restype = _c_int
_gdiplus.GdipSetPixelOffsetMode.argtypes = [_c_void_p, _c_int]
_gdiplus.GdipSetPixelOffsetMode.restype = _c_int

_gdiplus.GdipCreateSolidFill.argtypes = [_c_uint32, ctypes.POINTER(_c_void_p)]
_gdiplus.GdipCreateSolidFill.restype = _c_int
_gdiplus.GdipDeleteBrush.argtypes = [_c_void_p]
_gdiplus.GdipDeleteBrush.restype = _c_int

_gdiplus.GdipCreatePen1.argtypes = [
    _c_uint32,
    _c_float,
    _c_int,
    ctypes.POINTER(_c_void_p),
]
_gdiplus.GdipCreatePen1.restype = _c_int
_gdiplus.GdipDeletePen.argtypes = [_c_void_p]
_gdiplus.GdipDeletePen.restype = _c_int
_gdiplus.GdipSetPenStartCap.argtypes = [_c_void_p, _c_int]
_gdiplus.GdipSetPenStartCap.restype = _c_int
_gdiplus.GdipSetPenEndCap.argtypes = [_c_void_p, _c_int]
_gdiplus.GdipSetPenEndCap.restype = _c_int
_gdiplus.GdipSetPenLineJoin.argtypes = [_c_void_p, _c_int]
_gdiplus.GdipSetPenLineJoin.restype = _c_int
_gdiplus.GdipSetPenDashStyle.argtypes = [_c_void_p, _c_int]
_gdiplus.GdipSetPenDashStyle.restype = _c_int
_gdiplus.GdipSetPenDashArray.argtypes = [_c_void_p, ctypes.POINTER(_c_float), _c_int]
_gdiplus.GdipSetPenDashArray.restype = _c_int

_gdiplus.GdipDrawLine.argtypes = [
    _c_void_p,
    _c_void_p,
    _c_float,
    _c_float,
    _c_float,
    _c_float,
]
_gdiplus.GdipDrawLine.restype = _c_int
_gdiplus.GdipDrawLines.argtypes = [
    _c_void_p,
    _c_void_p,
    ctypes.POINTER(_PointF),
    _c_int,
]
_gdiplus.GdipDrawLines.restype = _c_int
_gdiplus.GdipDrawCurve2.argtypes = [
    _c_void_p,
    _c_void_p,
    ctypes.POINTER(_PointF),
    _c_int,
    _c_float,
]
_gdiplus.GdipDrawCurve2.restype = _c_int
_gdiplus.GdipDrawArc.argtypes = [
    _c_void_p,
    _c_void_p,
    _c_float,
    _c_float,
    _c_float,
    _c_float,
    _c_float,
    _c_float,
]
_gdiplus.GdipDrawArc.restype = _c_int
_gdiplus.GdipDrawEllipse.argtypes = [
    _c_void_p,
    _c_void_p,
    _c_float,
    _c_float,
    _c_float,
    _c_float,
]
_gdiplus.GdipDrawEllipse.restype = _c_int
_gdiplus.GdipFillEllipse.argtypes = [
    _c_void_p,
    _c_void_p,
    _c_float,
    _c_float,
    _c_float,
    _c_float,
]
_gdiplus.GdipFillEllipse.restype = _c_int
_gdiplus.GdipFillPolygon.argtypes = [
    _c_void_p,
    _c_void_p,
    ctypes.POINTER(_PointF),
    _c_int,
    _c_int,
]
_gdiplus.GdipFillPolygon.restype = _c_int
_gdiplus.GdipDrawPolygon.argtypes = [
    _c_void_p,
    _c_void_p,
    ctypes.POINTER(_PointF),
    _c_int,
]
_gdiplus.GdipDrawPolygon.restype = _c_int
_gdiplus.GdipFillRectangle.argtypes = [
    _c_void_p,
    _c_void_p,
    _c_float,
    _c_float,
    _c_float,
    _c_float,
]
_gdiplus.GdipFillRectangle.restype = _c_int

_gdiplus.GdipCreatePath.argtypes = [_c_int, ctypes.POINTER(_c_void_p)]
_gdiplus.GdipCreatePath.restype = _c_int
_gdiplus.GdipDeletePath.argtypes = [_c_void_p]
_gdiplus.GdipDeletePath.restype = _c_int
_gdiplus.GdipAddPathArc.argtypes = [
    _c_void_p,
    _c_float,
    _c_float,
    _c_float,
    _c_float,
    _c_float,
    _c_float,
]
_gdiplus.GdipAddPathArc.restype = _c_int
_gdiplus.GdipAddPathLine.argtypes = [
    _c_void_p,
    _c_float,
    _c_float,
    _c_float,
    _c_float,
]
_gdiplus.GdipAddPathLine.restype = _c_int
_gdiplus.GdipAddPathEllipse.argtypes = [
    _c_void_p,
    _c_float,
    _c_float,
    _c_float,
    _c_float,
]
_gdiplus.GdipAddPathEllipse.restype = _c_int
_gdiplus.GdipClosePathFigure.argtypes = [_c_void_p]
_gdiplus.GdipClosePathFigure.restype = _c_int
_gdiplus.GdipFillPath.argtypes = [_c_void_p, _c_void_p, _c_void_p]
_gdiplus.GdipFillPath.restype = _c_int
_gdiplus.GdipDrawPath.argtypes = [_c_void_p, _c_void_p, _c_void_p]
_gdiplus.GdipDrawPath.restype = _c_int

_gdiplus.GdipCreatePathGradientFromPath.argtypes = [
    _c_void_p,
    ctypes.POINTER(_c_void_p),
]
_gdiplus.GdipCreatePathGradientFromPath.restype = _c_int
_gdiplus.GdipSetPathGradientCenterColor.argtypes = [_c_void_p, _c_uint32]
_gdiplus.GdipSetPathGradientCenterColor.restype = _c_int
_gdiplus.GdipSetPathGradientSurroundColorsWithCount.argtypes = [
    _c_void_p,
    ctypes.POINTER(_c_uint32),
    ctypes.POINTER(_c_int),
]
_gdiplus.GdipSetPathGradientSurroundColorsWithCount.restype = _c_int

_gdiplus.GdipSetClipPath.argtypes = [_c_void_p, _c_void_p, _c_int]
_gdiplus.GdipSetClipPath.restype = _c_int
_gdiplus.GdipResetClip.argtypes = [_c_void_p]
_gdiplus.GdipResetClip.restype = _c_int

_gdiplus.GdipCreateFontFamilyFromName.argtypes = [
    wintypes.LPCWSTR,
    _c_void_p,
    ctypes.POINTER(_c_void_p),
]
_gdiplus.GdipCreateFontFamilyFromName.restype = _c_int
_gdiplus.GdipDeleteFontFamily.argtypes = [_c_void_p]
_gdiplus.GdipDeleteFontFamily.restype = _c_int
_gdiplus.GdipCreateFont.argtypes = [
    _c_void_p,
    _c_float,
    _c_int,
    _c_int,
    ctypes.POINTER(_c_void_p),
]
_gdiplus.GdipCreateFont.restype = _c_int
_gdiplus.GdipDeleteFont.argtypes = [_c_void_p]
_gdiplus.GdipDeleteFont.restype = _c_int

_gdiplus.GdipCreateStringFormat.argtypes = [
    _c_int,
    ctypes.c_uint16,
    ctypes.POINTER(_c_void_p),
]
_gdiplus.GdipCreateStringFormat.restype = _c_int
_gdiplus.GdipDeleteStringFormat.argtypes = [_c_void_p]
_gdiplus.GdipDeleteStringFormat.restype = _c_int
_gdiplus.GdipSetStringFormatAlign.argtypes = [_c_void_p, _c_int]
_gdiplus.GdipSetStringFormatAlign.restype = _c_int
_gdiplus.GdipSetStringFormatLineAlign.argtypes = [_c_void_p, _c_int]
_gdiplus.GdipSetStringFormatLineAlign.restype = _c_int
_gdiplus.GdipDrawString.argtypes = [
    _c_void_p,
    wintypes.LPCWSTR,
    _c_int,
    _c_void_p,
    ctypes.POINTER(_RectF),
    _c_void_p,
    _c_void_p,
]
_gdiplus.GdipDrawString.restype = _c_int
_gdiplus.GdipMeasureString.argtypes = [
    _c_void_p,
    wintypes.LPCWSTR,
    _c_int,
    _c_void_p,
    ctypes.POINTER(_RectF),
    _c_void_p,
    ctypes.POINTER(_RectF),
    ctypes.POINTER(_c_int),
    ctypes.POINTER(_c_int),
]
_gdiplus.GdipMeasureString.restype = _c_int


# ---------------------------------------------------------------------------
# Gdiplus runtime singleton
# ---------------------------------------------------------------------------


class GdipRuntime:
    """Thread-safe singleton managing GdiplusStartup / GdiplusShutdown."""

    _lock = threading.Lock()
    _token: Optional[_c_void_p] = None
    _started: bool = False
    _available: Optional[bool] = None

    @classmethod
    def ensure_started(cls) -> bool:
        if cls._available is not None:
            return cls._available
        with cls._lock:
            if cls._available is not None:
                return cls._available
            try:
                tok = _c_void_p()
                si = _GdiplusStartupInput(1, None, 0, 0)
                st = _gdiplus.GdiplusStartup(ctypes.byref(tok), ctypes.byref(si), None)
                if st == 0 and tok.value:
                    cls._token = tok
                    cls._started = True
                    cls._available = True
                    atexit.register(cls.shutdown)
                else:
                    cls._available = False
            except Exception:
                cls._available = False
            return bool(cls._available)

    @classmethod
    def shutdown(cls) -> None:
        with cls._lock:
            if cls._started and cls._token is not None:
                try:
                    _gdiplus.GdiplusShutdown(cls._token)
                except Exception:
                    pass
                cls._token = None
                cls._started = False


# ---------------------------------------------------------------------------
# 32-bit PARGB offscreen surface (`LayeredSurface`)
# ---------------------------------------------------------------------------


def _make_rounded_rect_path(
    x1: float, y1: float, x2: float, y2: float, radius: float
) -> _c_void_p:
    left = min(float(x1), float(x2))
    right = max(float(x1), float(x2))
    top = min(float(y1), float(y2))
    bottom = max(float(y1), float(y2))
    w = max(2.0, right - left)
    h = max(2.0, bottom - top)
    r = max(1.0, min(float(radius), w * 0.5 - 0.1, h * 0.5 - 0.1))
    d = max(1.0, r * 2.0)

    path = _c_void_p()
    _gdiplus.GdipCreatePath(FILL_MODE_ALTERNATE, ctypes.byref(path))
    _gdiplus.GdipAddPathArc(path, left, top, d, d, 180.0, 90.0)
    _gdiplus.GdipAddPathArc(path, right - d, top, d, d, 270.0, 90.0)
    _gdiplus.GdipAddPathArc(path, right - d, bottom - d, d, d, 0.0, 90.0)
    _gdiplus.GdipAddPathArc(path, left, bottom - d, d, d, 90.0, 90.0)
    _gdiplus.GdipClosePathFigure(path)
    return path


class LayeredSurface:
    """Offscreen 32-bit PARGB DIBSection wrapped in GDI+ Graphics for crisp ARGB overlays."""

    def __init__(self, width: int, height: int) -> None:
        if not GdipRuntime.ensure_started():
            raise RuntimeError("GDI+ runtime is unavailable.")
        self.width = max(1, int(width))
        self.height = max(1, int(height))

        self._mem_dc: Optional[_c_void_p] = None
        self._hbmp: Optional[_c_void_p] = None
        self._old_bmp: Optional[_c_void_p] = None
        self._bits_ptr: Optional[int] = None
        self._gdip_bmp: Optional[_c_void_p] = None
        self._gfx: Optional[_c_void_p] = None
        self._font_cache: Dict[Tuple[str, float, bool], Tuple[_c_void_p, _c_void_p]] = {}
        self._sf_cache: Dict[Tuple[int, int], _c_void_p] = {}

        self._alloc(self.width, self.height)

    def _alloc(self, width: int, height: int) -> None:
        self.width = max(1, int(width))
        self.height = max(1, int(height))

        hdc_screen = _user32.GetDC(None)
        try:
            mem_dc = _gdi32.CreateCompatibleDC(hdc_screen)
        finally:
            if hdc_screen:
                _user32.ReleaseDC(None, hdc_screen)
        if not mem_dc:
            raise OSError("CreateCompatibleDC failed")

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = self.width
        bmi.bmiHeader.biHeight = -self.height  # top-down 32bpp DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        bits = _c_void_p()
        hbmp = _gdi32.CreateDIBSection(
            mem_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0
        )
        if not hbmp or not bits.value:
            _gdi32.DeleteDC(mem_dc)
            raise OSError("CreateDIBSection failed")

        old_bmp = _gdi32.SelectObject(mem_dc, hbmp)

        gdip_bmp = _c_void_p()
        st1 = _gdiplus.GdipCreateBitmapFromScan0(
            self.width,
            self.height,
            self.width * 4,
            PIXEL_FORMAT_32BPP_PARGB,
            bits.value,
            ctypes.byref(gdip_bmp),
        )
        gfx = _c_void_p()
        st2 = _gdiplus.GdipGetImageGraphicsContext(gdip_bmp, ctypes.byref(gfx))
        if st1 != 0 or st2 != 0 or not gdip_bmp.value or not gfx.value:
            if gfx.value:
                _gdiplus.GdipDeleteGraphics(gfx)
            if gdip_bmp.value:
                _gdiplus.GdipDisposeImage(gdip_bmp)
            if old_bmp:
                _gdi32.SelectObject(mem_dc, old_bmp)
            _gdi32.DeleteObject(hbmp)
            _gdi32.DeleteDC(mem_dc)
            raise OSError(f"GDI+ bitmap/graphics creation failed ({st1}, {st2})")

        _gdiplus.GdipSetSmoothingMode(gfx, SMOOTHING_MODE_ANTIALIAS)
        _gdiplus.GdipSetTextRenderingHint(gfx, TEXT_RENDERING_ANTIALIAS)
        _gdiplus.GdipSetPixelOffsetMode(gfx, PIXEL_OFFSET_HIGH_QUALITY)

        self._mem_dc = mem_dc
        self._hbmp = hbmp
        self._old_bmp = old_bmp
        self._bits_ptr = int(bits.value)
        self._gdip_bmp = gdip_bmp
        self._gfx = gfx

    def _free_surface(self) -> None:
        if self._gfx:
            _gdiplus.GdipDeleteGraphics(self._gfx)
            self._gfx = None
        if self._gdip_bmp:
            _gdiplus.GdipDisposeImage(self._gdip_bmp)
            self._gdip_bmp = None
        if self._mem_dc and self._old_bmp:
            _gdi32.SelectObject(self._mem_dc, self._old_bmp)
            self._old_bmp = None
        if self._hbmp:
            _gdi32.DeleteObject(self._hbmp)
            self._hbmp = None
        if self._mem_dc:
            _gdi32.DeleteDC(self._mem_dc)
            self._mem_dc = None
        self._bits_ptr = None

    def resize(self, width: int, height: int) -> None:
        nw = max(1, int(width))
        nh = max(1, int(height))
        if nw == self.width and nh == self.height and self._gfx is not None:
            return
        self._free_surface()
        self._alloc(nw, nh)

    def dispose(self) -> None:
        for font, fam in list(self._font_cache.values()):
            try:
                _gdiplus.GdipDeleteFont(font)
            except Exception:
                pass
            try:
                _gdiplus.GdipDeleteFontFamily(fam)
            except Exception:
                pass
        self._font_cache.clear()
        for sf in list(self._sf_cache.values()):
            try:
                _gdiplus.GdipDeleteStringFormat(sf)
            except Exception:
                pass
        self._sf_cache.clear()
        self._free_surface()

    def __del__(self) -> None:
        try:
            self.dispose()
        except Exception:
            pass

    def _get_font(self, font_family: str, size_pt: float, bold: bool) -> _c_void_p:
        key = (str(font_family or "Segoe UI"), float(size_pt), bool(bold))
        cached = self._font_cache.get(key)
        if cached is not None:
            return cached[0]

        fam = _c_void_p()
        st = _gdiplus.GdipCreateFontFamilyFromName(key[0], None, ctypes.byref(fam))
        if st != 0 or not fam.value:
            _gdiplus.GdipCreateFontFamilyFromName("Segoe UI", None, ctypes.byref(fam))
        style = FONT_STYLE_BOLD if key[2] else FONT_STYLE_REGULAR
        font = _c_void_p()
        _gdiplus.GdipCreateFont(fam, key[1], style, UNIT_POINT, ctypes.byref(font))
        self._font_cache[key] = (font, fam)
        return font

    def _get_sf(self, align: str, valign: str) -> _c_void_p:
        h_map = {"left": STRING_ALIGN_NEAR, "center": STRING_ALIGN_CENTER, "right": STRING_ALIGN_FAR}
        v_map = {"top": STRING_ALIGN_NEAR, "center": STRING_ALIGN_CENTER, "bottom": STRING_ALIGN_FAR}
        ha = h_map.get(str(align).lower(), STRING_ALIGN_CENTER)
        va = v_map.get(str(valign).lower(), STRING_ALIGN_CENTER)
        key = (ha, va)
        cached = self._sf_cache.get(key)
        if cached is not None:
            return cached
        sf = _c_void_p()
        _gdiplus.GdipCreateStringFormat(0, 0, ctypes.byref(sf))
        _gdiplus.GdipSetStringFormatAlign(sf, ha)
        _gdiplus.GdipSetStringFormatLineAlign(sf, va)
        self._sf_cache[key] = sf
        return sf

    def _make_pen(
        self,
        color_argb: int,
        width: float,
        *,
        dash: bool = False,
        round_caps: bool = True,
    ) -> _c_void_p:
        pen = _c_void_p()
        _gdiplus.GdipCreatePen1(int(color_argb) & 0xFFFFFFFF, max(0.5, float(width)), UNIT_PIXEL, ctypes.byref(pen))
        if round_caps:
            _gdiplus.GdipSetPenStartCap(pen, LINE_CAP_ROUND)
            _gdiplus.GdipSetPenEndCap(pen, LINE_CAP_ROUND)
            _gdiplus.GdipSetPenLineJoin(pen, LINE_JOIN_ROUND)
        if dash:
            arr = (_c_float * 2)(3.2, 2.4)
            _gdiplus.GdipSetPenDashArray(pen, arr, 2)
        return pen

    def clear(self, color_argb: int = 0) -> None:
        if self._gfx:
            _gdiplus.GdipGraphicsClear(self._gfx, int(color_argb) & 0xFFFFFFFF)

    def draw_line(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        color_argb: int,
        width: float = 2.0,
        dash: bool = False,
    ) -> None:
        if not self._gfx:
            return
        pen = self._make_pen(color_argb, width, dash=dash)
        try:
            _gdiplus.GdipDrawLine(self._gfx, pen, float(x1), float(y1), float(x2), float(y2))
        finally:
            _gdiplus.GdipDeletePen(pen)

    def draw_polyline(
        self,
        pts: Sequence[Tuple[float, float]],
        color_argb: int,
        width: float = 2.5,
        closed: bool = False,
    ) -> None:
        if not self._gfx or len(pts) < 2:
            return
        arr = (_PointF * len(pts))(*[_PointF(float(x), float(y)) for x, y in pts])
        pen = self._make_pen(color_argb, width)
        try:
            if closed:
                _gdiplus.GdipDrawPolygon(self._gfx, pen, arr, len(pts))
            else:
                _gdiplus.GdipDrawLines(self._gfx, pen, arr, len(pts))
        finally:
            _gdiplus.GdipDeletePen(pen)

    def draw_curve(
        self,
        pts: Sequence[Tuple[float, float]],
        color_argb: int,
        width: float = 2.5,
        tension: float = 0.45,
    ) -> None:
        if not self._gfx or len(pts) < 2:
            return
        if len(pts) == 2:
            self.draw_line(pts[0][0], pts[0][1], pts[1][0], pts[1][1], color_argb, width=width)
            return
        arr = (_PointF * len(pts))(*[_PointF(float(x), float(y)) for x, y in pts])
        pen = self._make_pen(color_argb, width)
        try:
            _gdiplus.GdipDrawCurve2(self._gfx, pen, arr, len(pts), float(tension))
        finally:
            _gdiplus.GdipDeletePen(pen)

    def draw_arc(
        self,
        cx: float,
        cy: float,
        r: float,
        start_deg: float,
        sweep_deg: float,
        color_argb: int,
        width: float = 2.5,
    ) -> None:
        if not self._gfx or r <= 0.5:
            return
        d = float(r) * 2.0
        pen = self._make_pen(color_argb, width)
        try:
            _gdiplus.GdipDrawArc(
                self._gfx,
                pen,
                float(cx) - float(r),
                float(cy) - float(r),
                d,
                d,
                float(start_deg),
                float(sweep_deg),
            )
        finally:
            _gdiplus.GdipDeletePen(pen)

    def draw_ellipse(
        self,
        cx: float,
        cy: float,
        rx: float,
        ry: float,
        color_argb: int,
        width: float = 2.0,
        dash: bool = False,
    ) -> None:
        if not self._gfx or rx <= 0.2 or ry <= 0.2:
            return
        pen = self._make_pen(color_argb, width, dash=dash)
        try:
            _gdiplus.GdipDrawEllipse(
                self._gfx,
                pen,
                float(cx) - float(rx),
                float(cy) - float(ry),
                float(rx) * 2.0,
                float(ry) * 2.0,
            )
        finally:
            _gdiplus.GdipDeletePen(pen)

    def fill_ellipse(
        self,
        cx: float,
        cy: float,
        rx: float,
        ry: float,
        color_argb: int,
    ) -> None:
        if not self._gfx or rx <= 0.2 or ry <= 0.2:
            return
        brush = _c_void_p()
        _gdiplus.GdipCreateSolidFill(int(color_argb) & 0xFFFFFFFF, ctypes.byref(brush))
        try:
            _gdiplus.GdipFillEllipse(
                self._gfx,
                brush,
                float(cx) - float(rx),
                float(cy) - float(ry),
                float(rx) * 2.0,
                float(ry) * 2.0,
            )
        finally:
            _gdiplus.GdipDeleteBrush(brush)

    def fill_radial_glow(
        self,
        cx: float,
        cy: float,
        r: float,
        center_argb: int,
        edge_argb: int = 0x00000000,
    ) -> None:
        if not self._gfx or r <= 1.0:
            return
        path = _c_void_p()
        grad = _c_void_p()
        _gdiplus.GdipCreatePath(FILL_MODE_ALTERNATE, ctypes.byref(path))
        try:
            d = float(r) * 2.0
            _gdiplus.GdipAddPathEllipse(
                path, float(cx) - float(r), float(cy) - float(r), d, d
            )
            st = _gdiplus.GdipCreatePathGradientFromPath(path, ctypes.byref(grad))
            if st == 0 and grad.value:
                _gdiplus.GdipSetPathGradientCenterColor(grad, int(center_argb) & 0xFFFFFFFF)
                col = _c_uint32(int(edge_argb) & 0xFFFFFFFF)
                cnt = _c_int(1)
                _gdiplus.GdipSetPathGradientSurroundColorsWithCount(
                    grad, ctypes.byref(col), ctypes.byref(cnt)
                )
                _gdiplus.GdipFillPath(self._gfx, grad, path)
            else:
                self.fill_ellipse(cx, cy, r, r, center_argb)
        finally:
            if grad.value:
                _gdiplus.GdipDeleteBrush(grad)
            if path.value:
                _gdiplus.GdipDeletePath(path)

    def fill_rounded_rect(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        radius: float,
        fill_argb: int,
        stroke_argb: int = 0,
        stroke_width: float = 1.5,
    ) -> None:
        if not self._gfx:
            return
        path = _make_rounded_rect_path(x1, y1, x2, y2, radius)
        try:
            if (int(fill_argb) >> 24) & 0xFF:
                brush = _c_void_p()
                _gdiplus.GdipCreateSolidFill(int(fill_argb) & 0xFFFFFFFF, ctypes.byref(brush))
                try:
                    _gdiplus.GdipFillPath(self._gfx, brush, path)
                finally:
                    _gdiplus.GdipDeleteBrush(brush)
            if stroke_argb and ((int(stroke_argb) >> 24) & 0xFF):
                pen = self._make_pen(stroke_argb, stroke_width)
                try:
                    _gdiplus.GdipDrawPath(self._gfx, pen, path)
                finally:
                    _gdiplus.GdipDeletePen(pen)
        finally:
            _gdiplus.GdipDeletePath(path)

    def fill_polygon(
        self,
        pts: Sequence[Tuple[float, float]],
        fill_argb: int,
        stroke_argb: int = 0,
        stroke_width: float = 1.5,
    ) -> None:
        if not self._gfx or len(pts) < 3:
            return
        arr = (_PointF * len(pts))(*[_PointF(float(x), float(y)) for x, y in pts])
        if (int(fill_argb) >> 24) & 0xFF:
            brush = _c_void_p()
            _gdiplus.GdipCreateSolidFill(int(fill_argb) & 0xFFFFFFFF, ctypes.byref(brush))
            try:
                _gdiplus.GdipFillPolygon(
                    self._gfx, brush, arr, len(pts), FILL_MODE_ALTERNATE
                )
            finally:
                _gdiplus.GdipDeleteBrush(brush)
        if stroke_argb and ((int(stroke_argb) >> 24) & 0xFF):
            pen = self._make_pen(stroke_argb, stroke_width)
            try:
                _gdiplus.GdipDrawPolygon(self._gfx, pen, arr, len(pts))
            finally:
                _gdiplus.GdipDeletePen(pen)

    def draw_arrow(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        color_argb: int,
        width: float = 3.0,
        halo_argb: int = 0,
    ) -> None:
        if not self._gfx:
            return
        dx = float(x2) - float(x1)
        dy = float(y2) - float(y1)
        dist = math.hypot(dx, dy)
        if dist < 1.0:
            return
        ux, uy = dx / dist, dy / dist
        px, py = -uy, ux

        head_len = max(10.0, min(18.0, float(width) * 4.4))
        head_half_w = max(5.0, min(9.5, float(width) * 2.2))

        shaft_ex = float(x2) - ux * (head_len * 0.72)
        shaft_ey = float(y2) - uy * (head_len * 0.72)

        if halo_argb:
            self.draw_line(x1, y1, shaft_ex, shaft_ey, halo_argb, width=width * 2.3)
        self.draw_line(x1, y1, shaft_ex, shaft_ey, color_argb, width=width)

        base_x = float(x2) - ux * head_len
        base_y = float(y2) - uy * head_len
        head_pts = [
            (float(x2), float(y2)),
            (base_x + px * head_half_w, base_y + py * head_half_w),
            (base_x - px * head_half_w, base_y - py * head_half_w),
        ]
        self.fill_polygon(
            head_pts,
            fill_argb=color_argb,
            stroke_argb=halo_argb if halo_argb else 0,
            stroke_width=1.4,
        )

    def draw_spotlight(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        *,
        radius: float = 14.0,
        dim_alpha: int = 148,
        glow_hex: str = "#22d3ee",
    ) -> None:
        """Dim the entire surface around `(x1, y1, x2, y2)` with a soft cyan cutout rim."""
        if not self._gfx:
            return
        rx1, rx2 = min(float(x1), float(x2)), max(float(x1), float(x2))
        ry1, ry2 = min(float(y1), float(y2)), max(float(y1), float(y2))
        cutout = _make_rounded_rect_path(rx1, ry1, rx2, ry2, radius)
        try:
            _gdiplus.GdipSetClipPath(self._gfx, cutout, COMBINE_MODE_EXCLUDE)
            backdrop = _c_void_p()
            _gdiplus.GdipCreateSolidFill(
                argb(max(0, min(255, int(dim_alpha))), 2, 8, 18),
                ctypes.byref(backdrop),
            )
            try:
                _gdiplus.GdipFillRectangle(
                    self._gfx,
                    backdrop,
                    0.0,
                    0.0,
                    float(self.width),
                    float(self.height),
                )
            finally:
                _gdiplus.GdipDeleteBrush(backdrop)
            _gdiplus.GdipResetClip(self._gfx)
        finally:
            _gdiplus.GdipDeletePath(cutout)

        # 3-layer soft glowing border pushed outside the cutout so center stays crystal clear
        for pad, stroke_w, alpha in ((3.5, 6.0, 55), (1.8, 3.2, 130), (0.0, 1.8, 245)):
            rim_path = _make_rounded_rect_path(
                rx1 - pad,
                ry1 - pad,
                rx2 + pad,
                ry2 + pad,
                radius + pad,
            )
            pen = self._make_pen(hex_to_argb(glow_hex, alpha), stroke_w)
            try:
                _gdiplus.GdipDrawPath(self._gfx, pen, rim_path)
            finally:
                _gdiplus.GdipDeletePen(pen)
                _gdiplus.GdipDeletePath(rim_path)

    def measure_text(
        self,
        text: str,
        font_family: str = "Segoe UI",
        size_pt: float = 10.0,
        bold: bool = False,
    ) -> Tuple[float, float]:
        if not self._gfx or not text:
            return (0.0, 0.0)
        font = self._get_font(font_family, size_pt, bold)
        sf = self._get_sf("left", "top")
        layout = _RectF(0.0, 0.0, 4096.0, 2048.0)
        bounds = _RectF()
        fitted = _c_int()
        lines = _c_int()
        _gdiplus.GdipMeasureString(
            self._gfx,
            str(text),
            -1,
            font,
            ctypes.byref(layout),
            sf,
            ctypes.byref(bounds),
            ctypes.byref(fitted),
            ctypes.byref(lines),
        )
        return (float(bounds.Width), float(bounds.Height))

    def draw_text(
        self,
        text: str,
        x: float,
        y: float,
        color_argb: int,
        font_family: str = "Segoe UI",
        size_pt: float = 10.0,
        bold: bool = False,
        align: str = "center",
        valign: str = "center",
        max_width: float = 0.0,
        max_height: float = 0.0,
    ) -> None:
        if not self._gfx or not text:
            return
        txt = str(text)
        font = self._get_font(font_family, size_pt, bold)
        sf = self._get_sf(align, valign)

        if max_width > 0.0 and max_height > 0.0:
            box_w = float(max_width)
            box_h = float(max_height)
        else:
            mw, mh = self.measure_text(txt, font_family, size_pt, bold)
            box_w = float(max_width) if max_width > 0.0 else max(8.0, mw + 16.0)
            box_h = float(max_height) if max_height > 0.0 else max(8.0, mh + 12.0)

        a_low = str(align).lower()
        v_low = str(valign).lower()
        rx = float(x) if a_low == "left" else (float(x) - box_w if a_low == "right" else float(x) - box_w * 0.5)
        ry = float(y) if v_low == "top" else (float(y) - box_h if v_low == "bottom" else float(y) - box_h * 0.5)
        rect = _RectF(rx, ry, box_w, box_h)

        brush = _c_void_p()
        _gdiplus.GdipCreateSolidFill(int(color_argb) & 0xFFFFFFFF, ctypes.byref(brush))
        try:
            _gdiplus.GdipDrawString(self._gfx, txt, -1, font, ctypes.byref(rect), sf, brush)
        finally:
            _gdiplus.GdipDeleteBrush(brush)

    def as_numpy_bgra(self) -> np.ndarray:
        """Return a copy of the 32-bit PARGB surface as an `(H, W, 4)` uint8 BGRA array."""
        if not self._bits_ptr:
            return np.zeros((self.height, self.width, 4), dtype=np.uint8)
        nbytes = self.width * self.height * 4
        raw = (ctypes.c_ubyte * nbytes).from_address(self._bits_ptr)
        return np.array(raw, dtype=np.uint8).reshape((self.height, self.width, 4)).copy()

    def present(
        self, hwnd: int, left: int, top: int, master_alpha: int = 255
    ) -> bool:
        """Push the PARGB DIB surface directly onto a WS_EX_LAYERED HWND."""
        if not hwnd or not self._mem_dc:
            return False
        pt_dst = _POINT(int(left), int(top))
        sz = _SIZE(self.width, self.height)
        pt_src = _POINT(0, 0)
        blend = _BLENDFUNCTION(
            AC_SRC_OVER, 0, max(0, min(255, int(master_alpha))), AC_SRC_ALPHA
        )
        ok = _user32.UpdateLayeredWindow(
            int(hwnd),
            None,
            ctypes.byref(pt_dst),
            ctypes.byref(sz),
            self._mem_dc,
            ctypes.byref(pt_src),
            0,
            ctypes.byref(blend),
            ULW_ALPHA,
        )
        return bool(ok)


# ---------------------------------------------------------------------------
# Click-through Topmost Layered Win32 Window
# ---------------------------------------------------------------------------


class LayeredWin32Window:
    """Click-through, focus-safe, capture-excluded Win32 WS_EX_LAYERED window."""

    def __init__(
        self,
        title: str,
        width: int,
        height: int,
        left: int = 0,
        top: int = 0,
    ) -> None:
        self.title = str(title or "OpenJarvis Overlay")
        self.left = int(left)
        self.top = int(top)
        self.width = max(1, int(width))
        self.height = max(1, int(height))
        self.visible = False
        self.surface = LayeredSurface(self.width, self.height)

        ex_style = (
            WS_EX_LAYERED
            | WS_EX_TRANSPARENT
            | WS_EX_TOPMOST
            | WS_EX_NOACTIVATE
            | WS_EX_TOOLWINDOW
        )
        hinst = _kernel32.GetModuleHandleW(None)
        hwnd = _user32.CreateWindowExW(
            ex_style,
            "STATIC",
            self.title,
            WS_POPUP,
            self.left,
            self.top,
            self.width,
            self.height,
            None,
            None,
            hinst,
            None,
        )
        if not hwnd:
            self.surface.dispose()
            err = ctypes.get_last_error()
            raise OSError(f"CreateWindowExW failed (Win32 error {err})")

        self.hwnd: int = int(hwnd)
        try:
            if hasattr(_user32, "SetWindowDisplayAffinity"):
                _user32.SetWindowDisplayAffinity(self.hwnd, WDA_EXCLUDEFROMCAPTURE)
        except Exception:
            pass

    def show(self) -> None:
        if not self.hwnd:
            return
        _user32.SetWindowPos(
            self.hwnd,
            HWND_TOPMOST,
            self.left,
            self.top,
            self.width,
            self.height,
            SWP_NOACTIVATE | SWP_SHOWWINDOW,
        )
        self.visible = True

    def hide(self) -> None:
        if not self.hwnd:
            return
        _user32.ShowWindow(self.hwnd, SW_HIDE)
        self.visible = False

    def move_resize(self, left: int, top: int, width: int, height: int) -> None:
        self.left = int(left)
        self.top = int(top)
        nw = max(1, int(width))
        nh = max(1, int(height))
        if nw != self.width or nh != self.height:
            self.width = nw
            self.height = nh
            self.surface.resize(nw, nh)
        if self.hwnd:
            _user32.SetWindowPos(
                self.hwnd,
                HWND_TOPMOST,
                self.left,
                self.top,
                self.width,
                self.height,
                SWP_NOACTIVATE,
            )

    def present(self, master_alpha: int = 255) -> bool:
        if not self.hwnd:
            return False
        return self.surface.present(self.hwnd, self.left, self.top, master_alpha=master_alpha)

    def destroy(self) -> None:
        hwnd = getattr(self, "hwnd", 0)
        self.hwnd = 0
        self.visible = False
        if hwnd:
            try:
                _user32.DestroyWindow(hwnd)
            except Exception:
                pass
        if getattr(self, "surface", None) is not None:
            self.surface.dispose()


# ---------------------------------------------------------------------------
# Hold & Circle Gesture Detector (`EricTechPro/jarvis/ink.rs` port)
# ---------------------------------------------------------------------------


class InkCircleDetector:
    """Detect closed freehand ink loops while the user holds Ctrl+Alt and drags."""

    SMOOTH = 0.65
    MIN_RUN = 110.0
    CLOSE_GAP = 28.0
    MIN_SIDE = 26.0
    MIN_FILL = 0.28
    CAPTURE_PAD = 48
    MIN_CROP_W = 320
    MIN_CROP_H = 220

    def __init__(self) -> None:
        self.points: List[Tuple[float, float]] = []
        self._cum_dist: List[float] = []

    def reset(self) -> None:
        self.points.clear()
        self._cum_dist.clear()

    def add_point(self, x: float, y: float) -> bool:
        fx, fy = float(x), float(y)
        if not self.points:
            self.points.append((fx, fy))
            self._cum_dist.append(0.0)
            return True

        px, py = self.points[-1]
        sx = self.SMOOTH * fx + (1.0 - self.SMOOTH) * px
        sy = self.SMOOTH * fy + (1.0 - self.SMOOTH) * py
        step = math.hypot(sx - px, sy - py)
        if step < 2.5:
            return False
        self.points.append((sx, sy))
        self._cum_dist.append(self._cum_dist[-1] + step)
        return True

    def check_closed(self) -> Optional[List[Tuple[float, float]]]:
        """Return closed loop polygon if the recent stroke formed a 2D closed loop."""
        n = len(self.points)
        if n < 8:
            return None

        ex, ey = self.points[-1]
        end_dist = self._cum_dist[-1]

        # Find the most recent start index with enough arc length whose point is close to end
        for idx in range(n - 5, -1, -1):
            run_len = end_dist - self._cum_dist[idx]
            if run_len < self.MIN_RUN:
                continue
            sx, sy = self.points[idx]
            gap = math.hypot(ex - sx, ey - sy)
            if gap > self.CLOSE_GAP:
                continue

            loop = self.points[idx:]
            xs = [p[0] for p in loop]
            ys = [p[1] for p in loop]
            bw = max(xs) - min(xs)
            bh = max(ys) - min(ys)
            if bw < self.MIN_SIDE or bh < self.MIN_SIDE:
                continue

            aspect = min(bw, bh) / max(bw, bh)
            if aspect < 0.22:
                continue

            # Polygon shoelace area check so thin zig-zags aren't mistaken for circles
            closed = list(loop) + [loop[0]]
            area2 = 0.0
            for (x0, y0), (x1, y1) in zip(closed[:-1], closed[1:]):
                area2 += (x0 * y1) - (x1 * y0)
            area = abs(area2) * 0.5
            fill_ratio = area / max(1.0, bw * bh)
            if fill_ratio < self.MIN_FILL:
                continue

            return closed

        return None

    def compute_capture_box(
        self, loop_pts: Sequence[Tuple[float, float]], monitor: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Compute padded 1:1 crop rectangle inside `monitor` around `loop_pts`."""
        m_left = int(monitor.get("left", 0))
        m_top = int(monitor.get("top", 0))
        m_w = max(self.MIN_CROP_W, int(monitor.get("width", 1920)))
        m_h = max(self.MIN_CROP_H, int(monitor.get("height", 1080)))
        m_right = m_left + m_w
        m_bottom = m_top + m_h

        xs = [float(p[0]) for p in loop_pts]
        ys = [float(p[1]) for p in loop_pts]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)

        cx = int(round((min_x + max_x) * 0.5))
        cy = int(round((min_y + max_y) * 0.5))

        x1 = int(math.floor(min_x)) - self.CAPTURE_PAD
        y1 = int(math.floor(min_y)) - self.CAPTURE_PAD
        x2 = int(math.ceil(max_x)) + self.CAPTURE_PAD
        y2 = int(math.ceil(max_y)) + self.CAPTURE_PAD

        w = max(self.MIN_CROP_W, x2 - x1)
        h = max(self.MIN_CROP_H, y2 - y1)
        w = min(w, m_w)
        h = min(h, m_h)

        left = cx - (w // 2)
        top = cy - (h // 2)
        left = max(m_left, min(m_right - w, left))
        top = max(m_top, min(m_bottom - h, top))

        local_loop = [
            [round(float(px) - left, 1), round(float(py) - top, 1)]
            for px, py in loop_pts
        ]
        return {
            "left": int(left),
            "top": int(top),
            "width": int(w),
            "height": int(h),
            "circle_cx": cx,
            "circle_cy": cy,
            "local_loop": local_loop,
            "monitor": {
                "index": int(monitor.get("index", 0)),
                "left": m_left,
                "top": m_top,
                "width": int(monitor.get("width", m_w)),
                "height": int(monitor.get("height", m_h)),
                "primary": bool(monitor.get("primary", True)),
            },
        }


def draw_ink_on_rgb(
    rgb: np.ndarray, local_loop: Sequence[Sequence[float]]
) -> np.ndarray:
    """Draw a bright glowing cyan closed loop directly onto a 1:1 RGB crop."""
    if not local_loop or len(local_loop) < 2:
        return rgb
    from openjarvis.tools.desktop_vision import _draw_stroke_on_rgb

    pts: List[Tuple[float, float]] = [
        (float(p[0]), float(p[1]))
        for p in local_loop
        if isinstance(p, (list, tuple)) and len(p) >= 2
    ]
    return _draw_stroke_on_rgb(rgb, pts)


__all__ = [
    "argb",
    "hex_to_argb",
    "GdipRuntime",
    "LayeredSurface",
    "LayeredWin32Window",
    "InkCircleDetector",
    "draw_ink_on_rgb",
]
