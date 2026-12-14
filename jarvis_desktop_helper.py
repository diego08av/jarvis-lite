"""Lightweight native Windows desktop helper for OpenJarvis.

Runs directly on the user's real Windows desktop (WinSta0\\Default):
1. Always-alive floating Tony Stark Jarvis Buddy Orb (`BuddyWindow`) that
   smoothly follows the mouse cursor across monitors using spring physics,
   reacts dynamically to Live voice states (`idle`, `connecting`, `listening`,
   `thinking`, `speaking`), and displays live subtitle captions below the orb.
2. Transparent, click-through, focus-safe Tony Stark HUD screen overlay
   (`MarksOverlay`) driven by GET /v1/desktop/overlay-events (SSE) supporting
   rich screen marks, animated click pulses, and structured diagrams (`flow`,
   `mindmap`, `steps`, `bars`). Clearing marks NEVER hides the Buddy Orb.
3. Both windows apply `WDA_EXCLUDEFROMCAPTURE` (`SetWindowDisplayAffinity`) so
   Win32 GDI `BitBlt` captures always see the clean desktop underneath.
4. Global Windows hotkeys (30 Hz GetAsyncKeyState polling, zero hooks) with
   native Windows Live audio & global dictation (`NativeLiveVoiceBridge`):
   - Ctrl+Alt (held >= 100ms, without Shift/Tab/Delete) -> native Live voice PTT
   - Ctrl+Shift+V (held >= 220ms) -> native global dictation + active-app typing
"""

from __future__ import annotations

import argparse
import asyncio
import base64
from collections import deque
import ctypes
import ctypes.wintypes as wintypes
import http.client
import io
import json
import math
import os
import queue
import sys
import textwrap
import threading
import time
import urllib.parse
import uuid
import wave
from typing import Any, Dict, List, Optional, Sequence, Tuple

_HELPER_DIR = os.path.dirname(os.path.abspath(__file__))
if _HELPER_DIR and _HELPER_DIR not in sys.path:
    sys.path.insert(0, _HELPER_DIR)

try:
    import numpy as np
except Exception:
    np = None  # type: ignore[assignment]

try:
    from jarvis_gdiplus_overlay import (
        GdipRuntime,
        InkCircleDetector,
        LayeredSurface,
        LayeredWin32Window,
        argb,
        draw_ink_on_rgb,
        hex_to_argb,
    )

    _GDIPLUS_AVAILABLE = bool(GdipRuntime.ensure_started())
except Exception:
    GdipRuntime = None  # type: ignore[assignment,misc]
    InkCircleDetector = None  # type: ignore[assignment,misc]
    LayeredSurface = None  # type: ignore[assignment,misc]
    LayeredWin32Window = None  # type: ignore[assignment,misc]
    argb = None  # type: ignore[assignment]
    draw_ink_on_rgb = None  # type: ignore[assignment]
    hex_to_argb = None  # type: ignore[assignment]
    _GDIPLUS_AVAILABLE = False

# ---------------------------------------------------------------------------
# Win32 constants & API bindings
# ---------------------------------------------------------------------------

MUTEX_NAME = "OpenJarvisDesktopHelperMutex"
ERROR_ALREADY_EXISTS = 183

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

WDA_EXCLUDEFROMCAPTURE = 0x00000011

HWND_TOPMOST = ctypes.c_void_p(-1)
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040

GA_ROOT = 2
MONITORINFOF_PRIMARY = 0x00000001
SM_CXSCREEN = 0
SM_CYSCREEN = 1

VK_TAB = 0x09
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_ESCAPE = 0x1B
VK_DELETE = 0x2E
VK_V = 0x56

TRANSPARENT_BG = "#010101"
DEFAULT_API_URL = "http://127.0.0.1:8010"

BUDDY_W = 280
BUDDY_H = 228
BUDDY_CX = 140
BUDDY_CY = 74
BUDDY_FPS_MS = 16  # ~60 FPS

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32 = ctypes.WinDLL("user32", use_last_error=True)

_kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateMutexW.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL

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

try:
    _user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    _user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
except AttributeError:
    pass

_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_user32.GetAsyncKeyState.restype = ctypes.c_short

_user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
_user32.GetAncestor.restype = wintypes.HWND

_user32.GetSystemMetrics.argtypes = [ctypes.c_int]
_user32.GetSystemMetrics.restype = ctypes.c_int

_user32.SetWindowPos.argtypes = [
    wintypes.HWND,
    ctypes.c_void_p,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
_user32.SetWindowPos.restype = wintypes.BOOL

if ctypes.sizeof(ctypes.c_void_p) == 8:
    _GetWindowLongPtr = _user32.GetWindowLongPtrW
    _SetWindowLongPtr = _user32.SetWindowLongPtrW
    _LONG_PTR = ctypes.c_longlong
else:
    _GetWindowLongPtr = _user32.GetWindowLongW
    _SetWindowLongPtr = _user32.SetWindowLongW
    _LONG_PTR = ctypes.c_long

_GetWindowLongPtr.argtypes = [wintypes.HWND, ctypes.c_int]
_GetWindowLongPtr.restype = _LONG_PTR
_SetWindowLongPtr.argtypes = [wintypes.HWND, ctypes.c_int, _LONG_PTR]
_SetWindowLongPtr.restype = _LONG_PTR


class _POINT(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_long),
        ("y", ctypes.c_long),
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


_user32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
_user32.GetCursorPos.restype = wintypes.BOOL

_MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL,
    wintypes.HMONITOR,
    wintypes.HDC,
    ctypes.POINTER(_RECT),
    wintypes.LPARAM,
)

_user32.EnumDisplayMonitors.argtypes = [
    wintypes.HDC,
    ctypes.POINTER(_RECT),
    _MONITORENUMPROC,
    wintypes.LPARAM,
]
_user32.EnumDisplayMonitors.restype = wintypes.BOOL
_user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
_user32.GetMonitorInfoW.restype = wintypes.BOOL


def enable_dpi_awareness() -> None:
    try:
        ok = False
        if hasattr(_user32, "SetProcessDpiAwarenessContext"):
            ok = bool(_user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)))
        if not ok and hasattr(_user32, "SetProcessDPIAware"):
            _user32.SetProcessDPIAware()
    except Exception:
        pass


def get_cursor_pos() -> Tuple[int, int]:
    pt = _POINT()
    try:
        if _user32.GetCursorPos(ctypes.byref(pt)):
            return (int(pt.x), int(pt.y))
    except Exception:
        pass
    return (960, 540)


def get_monitors() -> List[Dict[str, Any]]:
    raw: List[Dict[str, Any]] = []

    def _cb(hmon: int, _hdc: int, _rect: Any, _lparam: int) -> bool:
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if _user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcMonitor
            raw.append(
                {
                    "left": int(r.left),
                    "top": int(r.top),
                    "width": max(1, int(r.right - r.left)),
                    "height": max(1, int(r.bottom - r.top)),
                    "primary": bool(info.dwFlags & MONITORINFOF_PRIMARY),
                }
            )
        return True

    _user32.EnumDisplayMonitors(None, None, _MONITORENUMPROC(_cb), 0)
    if not raw:
        raw.append(
            {
                "left": 0,
                "top": 0,
                "width": max(1, int(_user32.GetSystemMetrics(SM_CXSCREEN) or 1920)),
                "height": max(1, int(_user32.GetSystemMetrics(SM_CYSCREEN) or 1080)),
                "primary": True,
            }
        )
    raw.sort(key=lambda m: (not m["primary"], m["left"], m["top"]))
    return [{"index": i, **m} for i, m in enumerate(raw)]


def _monitor_containing_point(
    x: int, y: int, monitors: List[Dict[str, Any]]
) -> Dict[str, Any]:
    for mon in monitors:
        left = int(mon["left"])
        top = int(mon["top"])
        right = left + int(mon["width"])
        bottom = top + int(mon["height"])
        if left <= x < right and top <= y < bottom:
            return mon
    # Nearest monitor fallback
    best = monitors[0]
    best_dist = float("inf")
    for mon in monitors:
        cx = int(mon["left"]) + int(mon["width"]) * 0.5
        cy = int(mon["top"]) + int(mon["height"]) * 0.5
        d = math.hypot(x - cx, y - cy)
        if d < best_dist:
            best_dist = d
            best = mon
    return best


def _apply_click_through_window_styles(
    widget: Any,
    left: int,
    top: int,
    width: int,
    height: int,
    *,
    show: bool = True,
) -> int:
    """Apply click-through, topmost, focus-safe styles + exclude from capture."""
    widget.update_idletasks()
    wid = widget.winfo_id()
    hwnd = int(_user32.GetAncestor(wid, GA_ROOT) or wid)
    ex_style = _GetWindowLongPtr(hwnd, GWL_EXSTYLE)
    new_style = (
        ex_style
        | WS_EX_LAYERED
        | WS_EX_TRANSPARENT
        | WS_EX_TOPMOST
        | WS_EX_NOACTIVATE
        | WS_EX_TOOLWINDOW
    )
    _SetWindowLongPtr(hwnd, GWL_EXSTYLE, new_style)
    # Exclude overlay from Win32 GDI BitBlt / screen capture so Jarvis sees the clean screen
    try:
        if hasattr(_user32, "SetWindowDisplayAffinity"):
            _user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
    except Exception:
        pass
    flags = SWP_NOACTIVATE | SWP_FRAMECHANGED | (SWP_SHOWWINDOW if show else 0)
    _user32.SetWindowPos(
        hwnd,
        HWND_TOPMOST,
        int(left),
        int(top),
        int(width),
        int(height),
        flags,
    )
    return hwnd


def _terminate_existing_helpers(timeout: float = 1.8) -> int:
    """Terminate other running jarvis_desktop_helper.py python processes safely."""
    try:
        import psutil
    except Exception:
        return 0

    my_pid = os.getpid()
    protected_pids = {my_pid}
    try:
        ppid = os.getppid()
        if ppid:
            protected_pids.add(int(ppid))
    except Exception:
        pass
    try:
        me = psutil.Process(my_pid)
        for parent in me.parents():
            protected_pids.add(int(parent.pid))
    except Exception:
        pass

    targets: List[Any] = []
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            pid = int(proc.info.get("pid") or 0)
            if pid <= 0 or pid in protected_pids:
                continue
            name = str(proc.info.get("name") or "").lower()
            if not name.startswith("python"):
                continue
            cmdline = proc.info.get("cmdline") or []
            joined = " ".join(str(part) for part in cmdline).lower()
            if "jarvis_desktop_helper.py" in joined:
                targets.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
        except Exception:
            continue

    if not targets:
        return 0

    for proc in targets:
        try:
            proc.terminate()
        except Exception:
            pass

    try:
        _gone, alive = psutil.wait_procs(targets, timeout=max(0.2, float(timeout)))
    except Exception:
        alive = targets

    for proc in alive:
        try:
            proc.kill()
        except Exception:
            pass
    if alive:
        try:
            psutil.wait_procs(alive, timeout=0.6)
        except Exception:
            pass

    return len(targets)


def acquire_single_instance_mutex() -> Optional[int]:
    handle = _kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        return None
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        _kernel32.CloseHandle(handle)
        return None
    return int(handle)


def _is_key_down(vk: int) -> bool:
    return bool(_user32.GetAsyncKeyState(vk) & 0x8000)


# ---------------------------------------------------------------------------
# HTTP helpers (pure stdlib http.client — unbuffered SSE + async POST)
# ---------------------------------------------------------------------------


def _parse_api_url(api_url: str) -> Tuple[str, int, bool]:
    parsed = urllib.parse.urlparse(api_url)
    use_https = parsed.scheme.lower() == "https"
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if use_https else 80)
    return (host, port, use_https)


def _post_json_fire_and_forget(api_url: str, path: str, payload: Dict[str, Any]) -> None:
    def _send() -> None:
        host, port, use_https = _parse_api_url(api_url)
        conn_cls = (
            http.client.HTTPSConnection if use_https else http.client.HTTPConnection
        )
        conn = None
        try:
            conn = conn_cls(host, port, timeout=1.8)
            body = json.dumps(payload).encode("utf-8")
            conn.request(
                "POST",
                path,
                body=body,
                headers={"Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            resp.read()
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    threading.Thread(target=_send, daemon=True).start()


def _sse_overlay_listener(
    api_url: str,
    cmd_queue: "queue.Queue[Dict[str, Any]]",
    stop_event: threading.Event,
    native_audio: bool = False,
) -> None:
    """Auto-reconnecting SSE client for /v1/desktop/overlay-events."""
    host, port, use_https = _parse_api_url(api_url)
    conn_cls = (
        http.client.HTTPSConnection if use_https else http.client.HTTPConnection
    )
    stream_path = (
        "/v1/desktop/overlay-events?native_audio=1"
        if native_audio
        else "/v1/desktop/overlay-events"
    )
    backoff = 0.8

    while not stop_event.is_set():
        conn = None
        try:
            conn = conn_cls(host, port, timeout=25.0)
            conn.request(
                "GET",
                stream_path,
                headers={"Accept": "text/event-stream", "Cache-Control": "no-cache"},
            )
            resp = conn.getresponse()
            if resp.status != 200:
                raise RuntimeError(f"SSE status {resp.status}")

            backoff = 0.8
            while not stop_event.is_set():
                raw_line = resp.readline()
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="ignore").strip()
                if not line or line.startswith(":"):
                    continue
                if line.startswith("data:"):
                    json_str = line[5:].strip()
                    if not json_str:
                        continue
                    try:
                        event = json.loads(json_str)
                        if isinstance(event, dict):
                            event["_source"] = "sse"
                            cmd_queue.put_nowait(event)
                    except (json.JSONDecodeError, queue.Full):
                        pass
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        if not stop_event.is_set():
            stop_event.wait(backoff)
            backoff = min(2.5, backoff * 1.4)


# ---------------------------------------------------------------------------
# Native Windows Live Audio & Global Dictation (`NativeLiveVoiceBridge`)
# ---------------------------------------------------------------------------


def is_native_audio_available() -> bool:
    """Return True when sounddevice, numpy, and websockets are all importable."""
    try:
        import numpy  # noqa: F401
        import sounddevice  # noqa: F401
        import websockets  # noqa: F401

        return True
    except Exception:
        return False


def _pcm16_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = 16000) -> bytes:
    """Wrap raw mono Int16 PCM bytes into an in-memory WAV container."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def _build_multipart_wav_payload(
    wav_bytes: bytes,
    *,
    filename: str = "dictation.wav",
    language: str = "pt",
) -> Tuple[bytes, str]:
    """Build a multipart/form-data body for POST /v1/speech/transcribe."""
    boundary = f"----OpenJarvisBoundary{uuid.uuid4().hex}"
    parts: List[bytes] = [
        f"--{boundary}\r\n".encode("ascii"),
        b'Content-Disposition: form-data; name="language"\r\n\r\n',
        language.encode("utf-8"),
        b"\r\n",
        f"--{boundary}\r\n".encode("ascii"),
        (
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            "Content-Type: audio/wav\r\n\r\n"
        ).encode("utf-8"),
        wav_bytes,
        b"\r\n",
        f"--{boundary}--\r\n".encode("ascii"),
    ]
    return (b"".join(parts), f"multipart/form-data; boundary={boundary}")


class NativeLiveVoiceBridge:
    """Native Windows 16 kHz mic capture + 24 kHz gapless Live audio + dictation.

    Runs directly in the desktop helper so Ctrl+Alt (Live voice) and
    Ctrl+Shift+V (global dictation) work on ANY app/page even when Chrome is
    minimized, backgrounded, or closed.
    """

    INPUT_TARGET_RATE = 16000
    OUTPUT_SOURCE_RATE = 24000
    MAX_OUT_BUF_BYTES = 24000 * 2 * 30  # 30s safety cap

    def __init__(
        self,
        api_url: str = DEFAULT_API_URL,
        cmd_queue: Optional["queue.Queue[Dict[str, Any]]"] = None,
        stop_event: Optional[threading.Event] = None,
        *,
        mute_output: bool = False,
    ) -> None:
        self.api_url = (api_url or DEFAULT_API_URL).rstrip("/")
        self._cmd_queue = cmd_queue
        self._stop_event = stop_event or threading.Event()
        self._mute_output = bool(mute_output)

        # Output playback ring buffer (24 kHz mono Int16, or device fallback rate)
        self._out_lock = threading.Lock()
        self._out_buf = bytearray()
        self._out_stream_lock = threading.Lock()
        self._out_stream: Any = None
        self._out_sample_rate: int = self.OUTPUT_SOURCE_RATE

        # Input mic capture state (started ONLY while talking, open-call, or dictating)
        self._mic_lock = threading.Lock()
        self._in_stream: Any = None
        self._in_sample_rate: int = self.INPUT_TARGET_RATE
        self._mic_mode: Optional[str] = None  # "talk" | "open_call" | "dictate" | None
        self._mic_gate: bool = False
        self._open_call: bool = False
        self._open_call_muted: bool = False
        self._jarvis_speaking: bool = False
        self._barge_in_started: float = 0.0
        self._talk_gen: int = 0
        self._dictate_gen: int = 0
        self._dictate_chunks: List[bytes] = []

        # Ordered FIFO HTTP keep-alive worker for mirroring live state/captions to App HUD
        self._mirror_lock = threading.Lock()
        self._mirror_queue: "queue.Queue[Dict[str, Any]]" = queue.Queue(maxsize=96)
        self._mirror_thread: Optional[threading.Thread] = None
        self._last_partial_caption_at: float = 0.0

        # Dedicated asyncio daemon thread for warm WS /v1/live
        self._loop_lock = threading.Lock()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._loop_thread: Optional[threading.Thread] = None
        self._loop_ready = threading.Event()
        self._ws_connect_event: Optional[asyncio.Event] = None
        self._ws_stop_event: Optional[asyncio.Event] = None
        self._ws_out_queue: Optional["asyncio.Queue[Tuple[str, Any]]"] = None
        self._ws_connected: bool = False

    def is_mic_active(self) -> bool:
        return bool(self._mic_gate)

    def is_open_call(self) -> bool:
        return bool(self._open_call)

    def is_ws_active(self) -> bool:
        return bool(self._ws_connected)

    # -- UI queue & HUD mirror helpers --------------------------------------

    def _mirror_worker(self) -> None:
        host, port, use_https = _parse_api_url(self.api_url)
        conn_cls = http.client.HTTPSConnection if use_https else http.client.HTTPConnection
        conn: Optional[http.client.HTTPConnection] = None
        headers = {"Content-Type": "application/json", "Connection": "keep-alive"}
        while not self._stop_event.is_set():
            try:
                payload = self._mirror_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            for attempt in range(2):
                try:
                    if conn is None:
                        conn = conn_cls(host, port, timeout=2.5)
                    conn.request("POST", "/v1/desktop/live-mirror", body=body, headers=headers)
                    resp = conn.getresponse()
                    resp.read()
                    break
                except Exception:
                    try:
                        if conn is not None:
                            conn.close()
                    except Exception:
                        pass
                    conn = None
                    if attempt == 1:
                        break
        try:
            if conn is not None:
                conn.close()
        except Exception:
            pass

    def _post_mirror(self, payload: Dict[str, Any]) -> None:
        if self._stop_event.is_set() or not isinstance(payload, dict):
            return
        with self._mirror_lock:
            if self._mirror_thread is None or not self._mirror_thread.is_alive():
                t = threading.Thread(
                    target=self._mirror_worker,
                    name="jarvis-live-mirror",
                    daemon=True,
                )
                t.start()
                self._mirror_thread = t
        item = dict(payload)
        try:
            self._mirror_queue.put_nowait(item)
        except queue.Full:
            try:
                self._mirror_queue.get_nowait()
                self._mirror_queue.put_nowait(item)
            except Exception:
                pass

    def _emit_ui(self, event: Dict[str, Any]) -> None:
        if self._cmd_queue is None:
            return
        payload = dict(event)
        payload["_source"] = "native"
        try:
            self._cmd_queue.put_nowait(payload)
        except queue.Full:
            try:
                self._cmd_queue.get_nowait()
                self._cmd_queue.put_nowait(payload)
            except Exception:
                pass
        except Exception:
            pass

    def _set_buddy_state(self, state: str) -> None:
        self._emit_ui({"action": "buddy_state", "state": state})

    def _set_buddy_caption(self, text: str, done: bool = False) -> None:
        self._emit_ui({"action": "buddy_caption", "text": text, "done": bool(done)})

    def _build_ws_url(self) -> str:
        host, port, use_https = _parse_api_url(self.api_url)
        scheme = "wss" if use_https else "ws"
        return f"{scheme}://{host}:{port}/v1/live"

    def _ws_proxy_kwargs(self) -> Dict[str, Any]:
        host, _port, _use_https = _parse_api_url(self.api_url)
        if host.lower() in ("127.0.0.1", "localhost", "::1"):
            return {"proxy": None}
        return {}

    # -- Resampling helpers -------------------------------------------------

    @staticmethod
    def _resample_int16_mono(samples: Any, src_rate: int, dst_rate: int) -> bytes:
        import numpy as np

        arr = np.asarray(samples)
        if arr.ndim > 1:
            arr = arr[:, 0]
        if arr.size == 0:
            return b""
        if int(src_rate) == int(dst_rate):
            return np.ascontiguousarray(arr, dtype=np.int16).tobytes()
        n_in = int(arr.size)
        n_out = max(1, int(round(n_in * float(dst_rate) / float(src_rate))))
        x_old = np.linspace(0.0, 1.0, n_in, endpoint=False)
        x_new = np.linspace(0.0, 1.0, n_out, endpoint=False)
        out = np.interp(x_new, x_old, arr.astype(np.float32))
        return np.clip(np.round(out), -32768, 32767).astype(np.int16).tobytes()

    # -- 24 kHz mono Int16 gapless playback --------------------------------

    def _output_callback(
        self, outdata: Any, frames: int, _time_info: Any, _status: Any
    ) -> None:
        import numpy as np

        need_bytes = int(frames) * 2
        with self._out_lock:
            avail = len(self._out_buf)
            if avail >= need_bytes:
                chunk = bytes(self._out_buf[:need_bytes])
                del self._out_buf[:need_bytes]
            elif avail > 0:
                chunk = bytes(self._out_buf) + b"\x00" * (need_bytes - avail)
                self._out_buf.clear()
            else:
                chunk = b"\x00" * need_bytes
        outdata[:] = np.frombuffer(chunk, dtype=np.int16).reshape(frames, 1)

    def _ensure_output_stream(self) -> bool:
        if self._mute_output or self._stop_event.is_set():
            return False
        with self._out_stream_lock:
            if self._out_stream is not None:
                try:
                    if self._out_stream.active:
                        return True
                except Exception:
                    pass
                try:
                    self._out_stream.close()
                except Exception:
                    pass
                self._out_stream = None

            try:
                import sounddevice as sd

                try:
                    stream = sd.OutputStream(
                        samplerate=self.OUTPUT_SOURCE_RATE,
                        channels=1,
                        dtype="int16",
                        blocksize=1024,
                        callback=self._output_callback,
                    )
                    self._out_sample_rate = self.OUTPUT_SOURCE_RATE
                except Exception:
                    dev_info = sd.query_devices(kind="output")
                    dev_sr = int(round(float(dev_info.get("default_samplerate") or 48000)))
                    stream = sd.OutputStream(
                        samplerate=dev_sr,
                        channels=1,
                        dtype="int16",
                        blocksize=max(512, int(round(1024 * dev_sr / float(self.OUTPUT_SOURCE_RATE)))),
                        callback=self._output_callback,
                    )
                    self._out_sample_rate = dev_sr

                stream.start()
                self._out_stream = stream
                return True
            except Exception:
                self._out_stream = None
                return False

    def flush_playback(self) -> None:
        """Clear buffered 24 kHz output PCM immediately (barge-in / new PTT)."""
        with self._out_lock:
            self._out_buf.clear()

    def _enqueue_pcm_output(self, pcm_bytes: bytes) -> None:
        if self._mute_output or not pcm_bytes:
            return
        usable = len(pcm_bytes) & ~1
        if usable <= 0:
            return
        data = pcm_bytes[:usable]
        if not self._ensure_output_stream():
            return
        if self._out_sample_rate != self.OUTPUT_SOURCE_RATE:
            import numpy as np

            src_arr = np.frombuffer(data, dtype=np.int16)
            data = self._resample_int16_mono(
                src_arr, self.OUTPUT_SOURCE_RATE, self._out_sample_rate
            )
        with self._out_lock:
            self._out_buf.extend(data)
            max_bytes = int(self.MAX_OUT_BUF_BYTES * (self._out_sample_rate / float(self.OUTPUT_SOURCE_RATE)))
            if len(self._out_buf) > max_bytes:
                del self._out_buf[: len(self._out_buf) - max_bytes]

    def _enqueue_chime(
        self, f0: float = 520.0, f1: float = 880.0, dur_ms: int = 65
    ) -> None:
        """Push a soft Hanning-windowed 24 kHz Int16 sine sweep to output."""
        if self._mute_output:
            return
        try:
            import numpy as np

            sr = self.OUTPUT_SOURCE_RATE
            dur_s = max(0.01, float(dur_ms) / 1000.0)
            n = max(16, int(round(sr * dur_s)))
            t = np.linspace(0.0, dur_s, n, endpoint=False, dtype=np.float64)
            phase = 2.0 * math.pi * (f0 * t + 0.5 * (f1 - f0) * (t * t) / dur_s)
            window = np.hanning(n)
            samples = np.sin(phase) * window * (0.16 * 32767.0)
            pcm = np.clip(np.round(samples), -32768, 32767).astype(np.int16).tobytes()
            self._enqueue_pcm_output(pcm)
        except Exception:
            pass

    # -- 16 kHz mono Int16 mic capture (active during PTT / Open Call / dictate) --

    def _input_callback(
        self, indata: Any, _frames: int, _time_info: Any, _status: Any
    ) -> None:
        if not self._mic_gate:
            return
        mode = self._mic_mode
        if mode not in ("talk", "open_call", "dictate"):
            return
        try:
            pcm_16k = self._resample_int16_mono(
                indata, self._in_sample_rate, self.INPUT_TARGET_RATE
            )
        except Exception:
            return
        if not pcm_16k:
            return

        if mode == "talk":
            self._schedule_ws_send("audio", pcm_16k)
        elif mode == "open_call":
            # Local RMS barge-in cut-in during Open Call so headphones-free echo cut-off isn't delayed
            if np is not None:
                try:
                    with self._out_lock:
                        has_out = len(self._out_buf) > 0
                    if self._jarvis_speaking or has_out:
                        arr_f32 = np.asarray(indata, dtype=np.float32)
                        if arr_f32.ndim > 1:
                            arr_f32 = arr_f32[:, 0]
                        if arr_f32.size > 0:
                            rms = float(np.sqrt(np.mean((arr_f32 / 32768.0) ** 2)))
                            now = time.monotonic()
                            if rms > 0.045:
                                if self._barge_in_started <= 0.0:
                                    self._barge_in_started = now
                                elif (now - self._barge_in_started) >= 0.15:
                                    self.flush_playback()
                                    self._jarvis_speaking = False
                                    self._barge_in_started = 0.0
                                    self._set_buddy_state("listening")
                            else:
                                self._barge_in_started = 0.0
                    else:
                        self._barge_in_started = 0.0
                except Exception:
                    pass
            self._schedule_ws_send("audio", pcm_16k)
        elif mode == "dictate":
            with self._mic_lock:
                if self._mic_gate and self._mic_mode == "dictate":
                    self._dictate_chunks.append(pcm_16k)

    def _start_input_stream(self) -> bool:
        self._stop_input_stream()
        try:
            import sounddevice as sd

            try:
                stream = sd.InputStream(
                    samplerate=self.INPUT_TARGET_RATE,
                    channels=1,
                    dtype="int16",
                    blocksize=1024,
                    callback=self._input_callback,
                )
                self._in_sample_rate = self.INPUT_TARGET_RATE
            except Exception:
                dev_info = sd.query_devices(kind="input")
                dev_sr = int(round(float(dev_info.get("default_samplerate") or 48000)))
                blk = max(
                    512,
                    int(round(1024 * dev_sr / float(self.INPUT_TARGET_RATE))),
                )
                stream = sd.InputStream(
                    samplerate=dev_sr,
                    channels=1,
                    dtype="int16",
                    blocksize=blk,
                    callback=self._input_callback,
                )
                self._in_sample_rate = dev_sr

            stream.start()
            with self._mic_lock:
                self._in_stream = stream
            return True
        except Exception:
            self._set_buddy_caption("Microfone indisponível.", done=True)
            return False

    def _stop_input_stream(self) -> None:
        with self._mic_lock:
            stream = self._in_stream
            self._in_stream = None
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass

    # -- Dedicated asyncio daemon thread & warm /v1/live WebSocket ----------

    def _ensure_async_loop(self) -> None:
        with self._loop_lock:
            if self._loop_thread is not None and self._loop_thread.is_alive():
                return
            self._loop_ready.clear()
            self._loop_thread = threading.Thread(
                target=self._run_async_loop,
                name="jarvis-native-live-ws",
                daemon=True,
            )
            self._loop_thread.start()
        self._loop_ready.wait(timeout=3.0)

    def _run_async_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._ws_connect_event = asyncio.Event()
        self._ws_stop_event = asyncio.Event()
        self._ws_out_queue = asyncio.Queue(maxsize=192)
        self._loop_ready.set()
        try:
            loop.run_until_complete(self._ws_manager())
        except Exception:
            pass
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(
                        asyncio.gather(*pending, return_exceptions=True)
                    )
            except Exception:
                pass
            try:
                loop.close()
            except Exception:
                pass
            self._loop = None

    def _schedule_ws_send(
        self, kind: str, payload: Any, *, wake_connect: bool = False
    ) -> bool:
        loop = self._loop
        q = self._ws_out_queue
        if loop is None or q is None or loop.is_closed():
            return False

        def _put() -> None:
            if wake_connect and self._ws_connect_event is not None:
                self._ws_connect_event.set()
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait((kind, payload))
            except asyncio.QueueFull:
                pass

        try:
            loop.call_soon_threadsafe(_put)
            return True
        except Exception:
            return False

    async def _ws_manager(self) -> None:
        import websockets

        assert self._ws_connect_event is not None
        assert self._ws_stop_event is not None
        assert self._ws_out_queue is not None

        ws_url = self._build_ws_url()

        while not self._stop_event.is_set() and not self._ws_stop_event.is_set():
            # Wait until a talk session requests connection
            wait_conn = asyncio.create_task(self._ws_connect_event.wait())
            wait_stop = asyncio.create_task(self._ws_stop_event.wait())
            done, pending = await asyncio.wait(
                {wait_conn, wait_stop}, return_when=asyncio.FIRST_COMPLETED
            )
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

            if self._stop_event.is_set() or self._ws_stop_event.is_set():
                break

            try:
                async with websockets.connect(
                    ws_url,
                    open_timeout=8.0,
                    ping_interval=20.0,
                    ping_timeout=20.0,
                    max_size=8 * 1024 * 1024,
                    **self._ws_proxy_kwargs(),
                ) as ws:
                    self._ws_connected = True
                    close_session = asyncio.Event()

                    async def _sender() -> None:
                        assert self._ws_out_queue is not None
                        while not close_session.is_set():
                            kind, payload = await self._ws_out_queue.get()
                            if kind == "audio":
                                await ws.send(payload)
                            elif kind == "json":
                                await ws.send(json.dumps(payload, ensure_ascii=False))

                    async def _receiver() -> None:
                        async for raw in ws:
                            if close_session.is_set():
                                break
                            if isinstance(raw, (bytes, bytearray)):
                                self._jarvis_speaking = True
                                self._enqueue_pcm_output(bytes(raw))
                                continue
                            if not isinstance(raw, str):
                                continue
                            try:
                                msg = json.loads(raw)
                            except json.JSONDecodeError:
                                continue
                            if not isinstance(msg, dict):
                                continue
                            ev_type = str(msg.get("type") or "").strip().lower()
                            if ev_type == "state":
                                st = str(msg.get("state") or "idle").strip().lower()
                                if st == "speaking":
                                    self._jarvis_speaking = True
                                elif st in ("listening", "idle", "closed"):
                                    self._jarvis_speaking = False
                                if st == "closed":
                                    st = (
                                        ("muted" if self._open_call_muted else "open_call")
                                        if self._open_call
                                        else "idle"
                                    )
                                elif st == "listening":
                                    if self._open_call:
                                        st = "muted" if self._open_call_muted else "open_call"
                                    elif not self._mic_gate:
                                        st = "idle"
                                self._set_buddy_state(
                                    "idle" if st == "muted" else st
                                )
                                self._post_mirror(
                                    {
                                        "type": "state",
                                        "state": st,
                                        "open_call": self._open_call,
                                        "mic_muted": self._open_call_muted,
                                    }
                                )
                            elif ev_type == "turn_complete":
                                self._jarvis_speaking = False
                                next_st = (
                                    ("muted" if self._open_call_muted else "open_call")
                                    if self._open_call
                                    else ("listening" if self._mic_gate else "idle")
                                )
                                self._set_buddy_state(
                                    "idle" if next_st == "muted" else next_st
                                )
                                self._post_mirror(
                                    {
                                        "type": "turn_complete",
                                        "state": next_st,
                                        "open_call": self._open_call,
                                        "mic_muted": self._open_call_muted,
                                    }
                                )
                            elif ev_type == "caption":
                                who = str(msg.get("who") or "").strip().lower() or "jarvis"
                                txt = str(msg.get("text") or "").strip()
                                done = bool(msg.get("done", False))
                                if txt:
                                    if who == "jarvis":
                                        self._set_buddy_caption(txt, done=done)
                                    now = time.monotonic()
                                    if done or (now - self._last_partial_caption_at) >= 0.09:
                                        self._last_partial_caption_at = now
                                        self._post_mirror(
                                            {
                                                "type": "caption",
                                                "who": who,
                                                "text": txt,
                                                "done": done,
                                            }
                                        )
                            elif ev_type == "tool":
                                self._post_mirror(
                                    {
                                        "type": "tool",
                                        "name": str(msg.get("name") or ""),
                                        "args": msg.get("args")
                                        if isinstance(msg.get("args"), dict)
                                        else {},
                                        "result": str(msg.get("result") or "")[:400],
                                    }
                                )
                            elif ev_type == "vision":
                                mon = msg.get("monitor")
                                self._post_mirror(
                                    {
                                        "type": "vision",
                                        "monitor": mon if isinstance(mon, dict) else {},
                                    }
                                )
                            elif ev_type == "background_task":
                                title = str(msg.get("title") or "").strip()
                                summary = str(msg.get("summary") or "").strip()
                                if title:
                                    self._set_buddy_caption(title[:72], done=True)
                                self._post_mirror(
                                    {
                                        "type": "background_task",
                                        "status": str(msg.get("status") or ""),
                                        "title": title,
                                        "summary": summary[:450],
                                        "saved_path": str(msg.get("saved_path") or ""),
                                    }
                                )
                            elif ev_type == "interrupted":
                                self._jarvis_speaking = False
                                self.flush_playback()
                                if self._open_call:
                                    self._set_buddy_state("open_call")
                                self._post_mirror(
                                    {
                                        "type": "interrupted",
                                        "state": (
                                            ("muted" if self._open_call_muted else "open_call")
                                            if self._open_call
                                            else "idle"
                                        ),
                                        "open_call": self._open_call,
                                        "mic_muted": self._open_call_muted,
                                    }
                                )
                            elif ev_type == "error":
                                self._jarvis_speaking = False
                                err_txt = str(
                                    msg.get("message")
                                    or msg.get("reason")
                                    or "Erro na conexão Live."
                                ).strip()
                                self._set_buddy_caption(err_txt[:72], done=True)
                                self._set_buddy_state("idle")
                                self._post_mirror(
                                    {
                                        "type": "error",
                                        "reason": str(msg.get("reason") or ""),
                                        "message": err_txt,
                                        "open_call": False,
                                        "mic_muted": False,
                                    }
                                )
                                close_session.set()
                                try:
                                    await ws.close()
                                except Exception:
                                    pass
                                break

                    sender_task = asyncio.create_task(_sender())
                    receiver_task = asyncio.create_task(_receiver())
                    stop_task = asyncio.create_task(self._ws_stop_event.wait())
                    try:
                        await asyncio.wait(
                            {sender_task, receiver_task, stop_task},
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                    finally:
                        close_session.set()
                        for t in (sender_task, receiver_task, stop_task):
                            if not t.done():
                                t.cancel()
                        await asyncio.gather(
                            sender_task, receiver_task, stop_task, return_exceptions=True
                        )
            except Exception:
                if not self._stop_event.is_set() and not self._ws_stop_event.is_set():
                    self._set_buddy_caption("API Live indisponível.", done=True)
                    self._set_buddy_state("idle")
                    self._post_mirror(
                        {
                            "type": "error",
                            "reason": "network",
                            "message": "API Live indisponível.",
                            "open_call": False,
                            "mic_muted": False,
                        }
                    )
            finally:
                self._ws_connected = False
                self._jarvis_speaking = False
                # Reset connect trigger so next Ctrl+Alt cleanly reconnects on demand
                self._ws_connect_event.clear()
                if not self._mic_gate:
                    while not self._ws_out_queue.empty():
                        try:
                            self._ws_out_queue.get_nowait()
                        except asyncio.QueueEmpty:
                            break
                    self._set_buddy_state("idle")
                    self._post_mirror(
                        {
                            "type": "state",
                            "state": "idle",
                            "open_call": False,
                            "mic_muted": False,
                        }
                    )

    # -- Push-to-Talk & 1-Tap Global Open Call (Ctrl+Alt) + HUD control --

    def set_output_muted(self, muted: bool) -> None:
        self._mute_output = bool(muted)
        if self._mute_output:
            self.flush_playback()

    def send_text(self, text: str) -> None:
        clean = (text or "").strip()
        if not clean:
            return
        self.flush_playback()
        self._set_buddy_state("thinking")
        self._post_mirror(
            {
                "type": "state",
                "state": "thinking",
                "open_call": self._open_call,
                "mic_muted": self._open_call_muted,
            }
        )
        self._ensure_async_loop()
        self._schedule_ws_send(
            "json",
            {"type": "text", "text": clean},
            wake_connect=True,
        )

    def capture_screen(self, monitor: str = "cursor") -> None:
        self._ensure_async_loop()
        self._schedule_ws_send(
            "json",
            {"type": "capture_screen", "monitor": monitor or "cursor"},
            wake_connect=True,
        )

    def toggle_open_call(self) -> None:
        if self._open_call:
            self.stop_open_call()
        else:
            self.start_open_call()

    def hands_free_action(self) -> None:
        if not self._open_call:
            self.start_open_call()
            return
        if self._jarvis_speaking:
            self.flush_playback()
            with self._mic_lock:
                self._jarvis_speaking = False
                self._open_call_muted = False
                self._mic_mode = "open_call"
                self._mic_gate = True
            self._start_input_stream()
            self._set_buddy_state("open_call")
            self._post_mirror(
                {
                    "type": "state",
                    "state": "open_call",
                    "open_call": True,
                    "mic_muted": False,
                }
            )
            return
        with self._mic_lock:
            self._open_call_muted = not self._open_call_muted
            muted = self._open_call_muted
            self._mic_gate = not muted
        if muted:
            self._set_buddy_state("idle")
            self._set_buddy_caption("Microfone silenciado", done=True)
            self._post_mirror(
                {
                    "type": "state",
                    "state": "muted",
                    "open_call": True,
                    "mic_muted": True,
                }
            )
        else:
            self._start_input_stream()
            self._enqueue_chime(560.0, 880.0, 45)
            self._set_buddy_state("open_call")
            self._set_buddy_caption("Conversa livre ativa", done=False)
            self._post_mirror(
                {
                    "type": "state",
                    "state": "open_call",
                    "open_call": True,
                    "mic_muted": False,
                }
            )

    def on_talk_down(self, *, capture_vision: bool = True) -> None:
        self.flush_playback()
        self._enqueue_chime(520.0, 880.0, 65)
        self._set_buddy_state("listening")
        with self._mic_lock:
            self._talk_gen += 1
            self._open_call = False
            self._open_call_muted = False
            self._mic_mode = "talk"
            self._mic_gate = True
            self._barge_in_started = 0.0
        self._post_mirror(
            {
                "type": "state",
                "state": "listening",
                "open_call": False,
                "mic_muted": False,
            }
        )
        self._ensure_async_loop()
        if capture_vision:
            self._schedule_ws_send(
                "json",
                {"type": "capture_screen", "monitor": "cursor"},
                wake_connect=True,
            )
        else:
            # Wake WS connection smoothly even when auto-vision is paused
            if self._loop is not None and self._ws_connect_event is not None:
                try:
                    self._loop.call_soon_threadsafe(self._ws_connect_event.set)
                except Exception:
                    pass
        if not self._start_input_stream():
            with self._mic_lock:
                if self._mic_mode == "talk":
                    self._mic_gate = False
                    self._mic_mode = None
            self._set_buddy_state("idle")
            self._post_mirror(
                {
                    "type": "state",
                    "state": "idle",
                    "open_call": False,
                    "mic_muted": False,
                }
            )

    def on_talk_up(self) -> None:
        with self._mic_lock:
            if self._open_call or self._mic_mode == "open_call":
                return
            gen = self._talk_gen

        def _finish_talk() -> None:
            try:
                time.sleep(0.14)  # 140ms tail buffer so final syllable isn't clipped
                with self._mic_lock:
                    if (
                        gen != self._talk_gen
                        or self._mic_mode != "talk"
                        or self._open_call
                    ):
                        return
                    self._mic_gate = False
                    self._mic_mode = None
                self._stop_input_stream()
                sent = self._schedule_ws_send("json", {"type": "audio_end"})
                ws_pending = bool(
                    self._ws_connect_event is not None
                    and self._ws_connect_event.is_set()
                )
                if sent and (self._ws_connected or ws_pending):
                    self._set_buddy_state("thinking")
                    self._post_mirror(
                        {
                            "type": "state",
                            "state": "thinking",
                            "open_call": False,
                            "mic_muted": False,
                        }
                    )
                else:
                    self._set_buddy_state("idle")
                    self._post_mirror(
                        {
                            "type": "state",
                            "state": "idle",
                            "open_call": False,
                            "mic_muted": False,
                        }
                    )
            except Exception:
                self._set_buddy_state("idle")
                self._post_mirror(
                    {
                        "type": "state",
                        "state": "idle",
                        "open_call": False,
                        "mic_muted": False,
                    }
                )

        threading.Thread(
            target=_finish_talk, name="jarvis-talk-tail", daemon=True
        ).start()

    def start_open_call(self) -> None:
        """Start 1-tap continuous global hands-free Open Call on any Windows app."""
        self.flush_playback()
        self._enqueue_chime(480.0, 720.0, 55)
        self._enqueue_chime(720.0, 960.0, 65)
        with self._mic_lock:
            self._talk_gen += 1
            self._open_call = True
            self._open_call_muted = False
            self._mic_mode = "open_call"
            self._mic_gate = True
            self._barge_in_started = 0.0
        self._set_buddy_state("open_call")
        self._set_buddy_caption("Chamada livre ativa", done=False)
        self._post_mirror(
            {
                "type": "state",
                "state": "open_call",
                "open_call": True,
                "mic_muted": False,
            }
        )
        self._ensure_async_loop()
        self._schedule_ws_send(
            "json",
            {"type": "capture_screen", "monitor": "cursor"},
            wake_connect=True,
        )
        if not self._start_input_stream():
            with self._mic_lock:
                self._open_call = False
                self._open_call_muted = False
                self._mic_gate = False
                self._mic_mode = None
            self._set_buddy_state("idle")
            self._post_mirror(
                {
                    "type": "state",
                    "state": "idle",
                    "open_call": False,
                    "mic_muted": False,
                }
            )

    def promote_talk_to_open_call(self) -> None:
        """Upgrade an in-progress Ctrl+Alt PTT tap seamlessly into continuous Open Call."""
        promoted = False
        with self._mic_lock:
            if self._mic_mode == "talk" and self._mic_gate:
                self._talk_gen += 1
                self._open_call = True
                self._open_call_muted = False
                self._mic_mode = "open_call"
                self._barge_in_started = 0.0
                promoted = True
        if promoted:
            self._enqueue_chime(720.0, 960.0, 60)
            self._set_buddy_state("open_call")
            self._set_buddy_caption("Chamada livre ativa", done=False)
            self._post_mirror(
                {
                    "type": "state",
                    "state": "open_call",
                    "open_call": True,
                    "mic_muted": False,
                }
            )
        elif not self._open_call:
            self.start_open_call()

    def stop_open_call(self) -> None:
        """End hands-free Open Call cleanly and trigger post-call learning on server."""
        with self._mic_lock:
            was_open = self._open_call or self._mic_mode == "open_call"
            self._talk_gen += 1
            self._open_call = False
            self._open_call_muted = False
            if self._mic_mode == "open_call":
                self._mic_mode = None
                self._mic_gate = False
            self._jarvis_speaking = False
            self._barge_in_started = 0.0
        self._stop_input_stream()
        self.flush_playback()
        if was_open:
            self._enqueue_chime(680.0, 420.0, 75)
        self._schedule_ws_send("json", {"type": "end_call"})
        self._set_buddy_state("idle")
        self._set_buddy_caption("Chamada encerrada", done=True)
        self._post_mirror(
            {
                "type": "state",
                "state": "idle",
                "open_call": False,
                "mic_muted": False,
            }
        )

    def send_circled_area(self, rect: Dict[str, Any], png_bytes: bytes) -> None:
        """Send 1:1 cropped circled PNG to both active WS /v1/live and /v1/desktop/circle."""
        if not png_bytes or not isinstance(rect, dict):
            return
        b64 = base64.b64encode(png_bytes).decode("ascii")
        compact_rect: Dict[str, Any] = {
            "left": int(rect.get("left", 0)),
            "top": int(rect.get("top", 0)),
            "width": int(rect.get("width", 1)),
            "height": int(rect.get("height", 1)),
            "circle_cx": int(rect.get("circle_cx", 0)),
            "circle_cy": int(rect.get("circle_cy", 0)),
        }
        if isinstance(rect.get("monitor"), dict):
            compact_rect["monitor"] = dict(rect["monitor"])

        self._ensure_async_loop()
        self._schedule_ws_send(
            "json",
            {"type": "circled_area", "rect": compact_rect, "data": b64},
            wake_connect=True,
        )
        _post_json_fire_and_forget(
            self.api_url,
            "/v1/desktop/circle",
            {"rect": compact_rect, "image_b64": b64},
        )
        self._post_mirror(
            {
                "type": "vision",
                "monitor": compact_rect.get("monitor") or compact_rect,
            }
        )

    # -- Native Global Dictation (Ctrl+Shift+V held >= 220ms) --------------

    def on_dictate_down(self) -> None:
        self.flush_playback()
        self._enqueue_chime(660.0, 980.0, 60)
        self._set_buddy_state("listening")
        self._set_buddy_caption("Ditando...", done=False)
        with self._mic_lock:
            self._dictate_gen += 1
            self._dictate_chunks.clear()
            self._mic_mode = "dictate"
            self._mic_gate = True
        if not self._start_input_stream():
            with self._mic_lock:
                if self._mic_mode == "dictate":
                    self._mic_gate = False
                    self._mic_mode = None
            self._set_buddy_state("idle")

    def on_dictate_up(self) -> None:
        with self._mic_lock:
            gen = self._dictate_gen

        def _finish_dictate() -> None:
            time.sleep(0.12)  # 120ms tail buffer
            with self._mic_lock:
                if gen != self._dictate_gen or self._mic_mode != "dictate":
                    return
                self._mic_gate = False
                self._mic_mode = None
                pcm_data = b"".join(self._dictate_chunks)
                self._dictate_chunks.clear()
            self._stop_input_stream()
            self._set_buddy_state("thinking")

            try:
                if not pcm_data:
                    self._set_buddy_caption("Sem fala detectada.", done=True)
                    return
                wav_bytes = _pcm16_to_wav_bytes(pcm_data, self.INPUT_TARGET_RATE)
                body, content_type = _build_multipart_wav_payload(
                    wav_bytes, filename="dictation.wav", language="pt"
                )
                host, port, use_https = _parse_api_url(self.api_url)
                conn_cls = (
                    http.client.HTTPSConnection
                    if use_https
                    else http.client.HTTPConnection
                )
                conn = conn_cls(host, port, timeout=20.0)
                try:
                    conn.request(
                        "POST",
                        "/v1/speech/transcribe",
                        body=body,
                        headers={"Content-Type": content_type},
                    )
                    resp = conn.getresponse()
                    raw_resp = resp.read()
                    if resp.status != 200:
                        self._set_buddy_caption("Erro na transcrição.", done=True)
                        return
                finally:
                    try:
                        conn.close()
                    except Exception:
                        pass

                parsed = json.loads(raw_resp.decode("utf-8", errors="ignore") or "{}")
                transcript = str(parsed.get("text") or "").strip()
                if not transcript:
                    self._set_buddy_caption("Sem fala detectada.", done=True)
                    return

                conn2 = conn_cls(host, port, timeout=10.0)
                try:
                    type_body = json.dumps(
                        {"text": transcript, "press_enter": False},
                        ensure_ascii=False,
                    ).encode("utf-8")
                    conn2.request(
                        "POST",
                        "/v1/desktop/type",
                        body=type_body,
                        headers={"Content-Type": "application/json"},
                    )
                    resp2 = conn2.getresponse()
                    resp2.read()
                    if resp2.status == 200:
                        self._set_buddy_caption("Digitado!", done=True)
                    else:
                        self._set_buddy_caption("Erro ao digitar.", done=True)
                finally:
                    try:
                        conn2.close()
                    except Exception:
                        pass
            except Exception:
                self._set_buddy_caption("Falha no ditado.", done=True)
            finally:
                self._set_buddy_state("idle")

        threading.Thread(
            target=_finish_dictate, name="jarvis-dictate-worker", daemon=True
        ).start()

    # -- Automated silent E2E probe against /v1/live -----------------------

    def probe_live_text(self, text: str, timeout: float = 12.0) -> Dict[str, Any]:
        """Send a text turn to /v1/live and collect 24 kHz PCM bytes & captions.

        Honors `mute_output=True` for completely silent automated verification.
        """
        t0 = time.monotonic()

        async def _run_probe() -> Dict[str, Any]:
            import websockets

            ws_url = self._build_ws_url()
            pcm_bytes = 0
            pcm_chunks = 0
            states: List[str] = []
            captions: List[str] = []
            turn_complete = False
            error_msg: Optional[str] = None

            deadline = time.monotonic() + max(1.0, float(timeout))
            async with websockets.connect(
                ws_url,
                open_timeout=min(8.0, max(1.0, float(timeout))),
                max_size=8 * 1024 * 1024,
                **self._ws_proxy_kwargs(),
            ) as ws:
                await ws.send(
                    json.dumps({"type": "text", "text": str(text)}, ensure_ascii=False)
                )
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
                    except asyncio.TimeoutError:
                        break
                    except Exception:
                        break

                    if isinstance(raw, (bytes, bytearray)):
                        chunk = bytes(raw)
                        pcm_bytes += len(chunk)
                        pcm_chunks += 1
                        if not self._mute_output:
                            self._enqueue_pcm_output(chunk)
                        continue
                    if not isinstance(raw, str):
                        continue
                    try:
                        msg = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(msg, dict):
                        continue
                    ev_type = str(msg.get("type") or "").strip().lower()
                    if ev_type == "state":
                        states.append(str(msg.get("state") or ""))
                    elif ev_type == "caption":
                        if str(msg.get("who") or "").lower() == "jarvis":
                            cap = str(msg.get("text") or "").strip()
                            if cap:
                                captions.append(cap)
                    elif ev_type == "turn_complete":
                        turn_complete = True
                        break
                    elif ev_type == "error":
                        error_msg = str(
                            msg.get("message") or msg.get("reason") or "error"
                        )
                        break

            return {
                "ok": pcm_bytes > 0 and error_msg is None,
                "pcm_bytes": pcm_bytes,
                "pcm_chunks": pcm_chunks,
                "sample_rate": self.OUTPUT_SOURCE_RATE,
                "duration_sec": round(
                    pcm_bytes / float(self.OUTPUT_SOURCE_RATE * 2), 3
                ),
                "caption": captions[-1] if captions else "",
                "states": states,
                "turn_complete": turn_complete,
                "error": error_msg,
                "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
            }

        try:
            return asyncio.run(_run_probe())
        except Exception as exc:
            return {
                "ok": False,
                "pcm_bytes": 0,
                "pcm_chunks": 0,
                "sample_rate": self.OUTPUT_SOURCE_RATE,
                "duration_sec": 0.0,
                "caption": "",
                "states": [],
                "turn_complete": False,
                "error": str(exc),
                "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
            }

    def close(self) -> None:
        """Stop mic capture, output stream, and background WS event loop cleanly."""
        with self._mic_lock:
            self._mic_gate = False
            self._mic_mode = None
        self._stop_input_stream()
        self.flush_playback()

        with self._out_stream_lock:
            out_stream = self._out_stream
            self._out_stream = None
        if out_stream is not None:
            try:
                out_stream.stop()
            except Exception:
                pass
            try:
                out_stream.close()
            except Exception:
                pass

        loop = self._loop
        stop_ev = self._ws_stop_event
        if loop is not None and stop_ev is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(stop_ev.set)
            except Exception:
                pass
        thread = self._loop_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.2)


# ---------------------------------------------------------------------------
# Global Windows Hotkeys poller (30 Hz, zero hooks)
# ---------------------------------------------------------------------------


def _emit_cmd(
    cmd_queue: Optional["queue.Queue[Dict[str, Any]]"], event: Dict[str, Any]
) -> None:
    if cmd_queue is None:
        return
    try:
        if cmd_queue.full():
            try:
                cmd_queue.get_nowait()
            except queue.Empty:
                pass
        cmd_queue.put_nowait(event)
    except Exception:
        pass


def _capture_and_send_circle(
    api_url: str,
    native_bridge: Optional[NativeLiveVoiceBridge],
    rect_meta: Dict[str, Any],
) -> None:
    try:
        from openjarvis.tools.desktop_vision import capture_region_png

        crop_png = capture_region_png(
            rect_meta["left"],
            rect_meta["top"],
            rect_meta["width"],
            rect_meta["height"],
            stroke_points=[
                (float(p[0]), float(p[1]))
                for p in (rect_meta.get("local_loop") or [])
                if isinstance(p, (list, tuple)) and len(p) >= 2
            ],
        )
    except Exception:
        crop_png = b""

    if native_bridge is not None and crop_png:
        native_bridge.send_circled_area(rect_meta, crop_png)
        return

    b64 = base64.b64encode(crop_png).decode("ascii") if crop_png else None
    compact_rect = {
        "left": int(rect_meta.get("left", 0)),
        "top": int(rect_meta.get("top", 0)),
        "width": int(rect_meta.get("width", 1)),
        "height": int(rect_meta.get("height", 1)),
        "circle_cx": int(rect_meta.get("circle_cx", 0)),
        "circle_cy": int(rect_meta.get("circle_cy", 0)),
        "monitor": dict(rect_meta.get("monitor") or {}),
    }
    _post_json_fire_and_forget(
        api_url,
        "/v1/desktop/circle",
        {"rect": compact_rect, "image_b64": b64},
    )


def _hotkey_poller(
    api_url: str,
    stop_event: threading.Event,
    native_bridge: Optional[NativeLiveVoiceBridge] = None,
    cmd_queue: Optional["queue.Queue[Dict[str, Any]]"] = None,
) -> None:
    """Poll Ctrl+Alt (1-tap Open Call / Hold PTT / Hold+Move Ink Circle) and Ctrl+Shift+V (dictate) at 60 Hz."""
    press_start: Optional[float] = None
    ptt_started = False
    was_open_call = False
    start_cursor: Tuple[int, int] = (0, 0)
    dragged = False
    circle_closed_loop: Optional[List[Tuple[float, float]]] = None
    ink_mon: Optional[Dict[str, Any]] = None
    ink_detector = InkCircleDetector() if InkCircleDetector is not None else None

    dictate_hold_start: Optional[float] = None
    dictate_active = False

    prev_esc_down = False
    last_esc_tap = 0.0

    poll_interval = 1.0 / 60.0
    ptt_delay_s = 0.06
    tap_max_s = 0.28
    dictate_hold_s = 0.22
    handled_natively = native_bridge is not None

    while not stop_event.is_set():
        now = time.monotonic()

        ctrl = _is_key_down(VK_CONTROL)
        alt = _is_key_down(VK_MENU)
        shift = _is_key_down(VK_SHIFT)
        tab = _is_key_down(VK_TAB)
        delete = _is_key_down(VK_DELETE)
        v_key = _is_key_down(VK_V)
        esc_down = _is_key_down(VK_ESCAPE)

        # Double-tap Esc safety hang-up while in Global Open Call
        if esc_down and not prev_esc_down:
            if native_bridge is not None and native_bridge.is_open_call():
                if last_esc_tap > 0.0 and (now - last_esc_tap) <= 0.45:
                    native_bridge.stop_open_call()
                    last_esc_tap = 0.0
                else:
                    last_esc_tap = now
            else:
                last_esc_tap = 0.0
        prev_esc_down = esc_down

        # 1) Ctrl+Alt (without Shift / Tab / Delete) -> 1-Tap Open Call / Hold PTT / Hold+Circle
        talk_combo = ctrl and alt and (not shift) and (not tab) and (not delete)
        if talk_combo and not dictate_active:
            if press_start is None:
                press_start = now
                ptt_started = False
                dragged = False
                circle_closed_loop = None
                was_open_call = bool(
                    native_bridge is not None and native_bridge.is_open_call()
                )
                start_cursor = get_cursor_pos()
                if ink_detector is not None:
                    ink_detector.reset()
                try:
                    ink_mon = _monitor_containing_point(
                        start_cursor[0], start_cursor[1], get_monitors()
                    )
                except Exception:
                    ink_mon = None
            else:
                if (
                    not was_open_call
                    and not ptt_started
                    and (now - press_start) >= ptt_delay_s
                ):
                    ptt_started = True
                    if native_bridge is not None:
                        native_bridge.on_talk_down()
                    _post_json_fire_and_forget(
                        api_url,
                        "/v1/desktop/hotkey",
                        {
                            "event": "ptt_down",
                            "mode": "talk",
                            "handled_natively": handled_natively,
                        },
                    )

                if ink_detector is not None:
                    mx, my = get_cursor_pos()
                    if (
                        not dragged
                        and math.hypot(mx - start_cursor[0], my - start_cursor[1]) >= 24.0
                    ):
                        dragged = True
                        ink_detector.add_point(start_cursor[0], start_cursor[1])
                        ink_detector.add_point(mx, my)
                        if native_bridge is not None:
                            native_bridge._set_buddy_state("circling")
                        _emit_cmd(
                            cmd_queue,
                            {
                                "action": "ink",
                                "points": list(ink_detector.points),
                                "closed": False,
                                "monitor": ink_mon,
                                "_source": "native",
                            },
                        )
                    elif dragged and circle_closed_loop is None:
                        if ink_detector.add_point(mx, my):
                            loop = ink_detector.check_closed()
                            if loop is not None:
                                circle_closed_loop = loop
                                if native_bridge is not None:
                                    native_bridge._enqueue_chime(820.0, 1140.0, 45)
                                    native_bridge._set_buddy_caption(
                                        "Área circulada!", done=True
                                    )
                                _emit_cmd(
                                    cmd_queue,
                                    {
                                        "action": "ink",
                                        "points": list(loop),
                                        "closed": True,
                                        "monitor": ink_mon,
                                        "_source": "native",
                                    },
                                )
                            else:
                                _emit_cmd(
                                    cmd_queue,
                                    {
                                        "action": "ink",
                                        "points": list(ink_detector.points),
                                        "closed": False,
                                        "monitor": ink_mon,
                                        "_source": "native",
                                    },
                                )
        elif press_start is not None:
            elapsed = now - press_start
            if circle_closed_loop is not None and ink_detector is not None:
                mon_use = ink_mon or get_monitors()[0]
                rect_meta = ink_detector.compute_capture_box(circle_closed_loop, mon_use)
                threading.Thread(
                    target=_capture_and_send_circle,
                    args=(api_url, native_bridge, rect_meta),
                    name="jarvis-circle-send",
                    daemon=True,
                ).start()
                _emit_cmd(
                    cmd_queue,
                    {
                        "action": "ink_fade",
                        "duration": 1.1,
                        "_source": "native",
                    },
                )
                if ptt_started and not was_open_call:
                    if native_bridge is not None:
                        native_bridge.on_talk_up()
                    _post_json_fire_and_forget(
                        api_url,
                        "/v1/desktop/hotkey",
                        {
                            "event": "ptt_up",
                            "mode": "talk",
                            "handled_natively": handled_natively,
                        },
                    )
                elif was_open_call and native_bridge is not None:
                    native_bridge._set_buddy_state("open_call")
            elif dragged:
                _emit_cmd(
                    cmd_queue,
                    {
                        "action": "ink_fade",
                        "duration": 0.45,
                        "_source": "native",
                    },
                )
                if ptt_started and not was_open_call:
                    if native_bridge is not None:
                        native_bridge.on_talk_up()
                    _post_json_fire_and_forget(
                        api_url,
                        "/v1/desktop/hotkey",
                        {
                            "event": "ptt_up",
                            "mode": "talk",
                            "handled_natively": handled_natively,
                        },
                    )
                elif was_open_call and native_bridge is not None:
                    native_bridge._set_buddy_state("open_call")
            else:
                if elapsed < tap_max_s:
                    # Quick Tap -> toggle Global Open Call ON / OFF
                    if was_open_call:
                        if native_bridge is not None:
                            native_bridge.stop_open_call()
                    elif elapsed >= 0.03:
                        if native_bridge is not None:
                            if ptt_started:
                                native_bridge.promote_talk_to_open_call()
                            else:
                                native_bridge.start_open_call()
                        else:
                            _post_json_fire_and_forget(
                                api_url,
                                "/v1/desktop/hotkey",
                                {
                                    "event": "ptt_down",
                                    "mode": "talk",
                                    "handled_natively": False,
                                },
                            )
                else:
                    if ptt_started and not was_open_call:
                        if native_bridge is not None:
                            native_bridge.on_talk_up()
                        _post_json_fire_and_forget(
                            api_url,
                            "/v1/desktop/hotkey",
                            {
                                "event": "ptt_up",
                                "mode": "talk",
                                "handled_natively": handled_natively,
                            },
                        )

            press_start = None
            ptt_started = False
            was_open_call = False
            dragged = False
            circle_closed_loop = None
            if ink_detector is not None:
                ink_detector.reset()

        # 2) Ctrl+Shift+V (held >= 220ms so quick tap still pastes plain text!) -> Dictate
        dictate_combo = ctrl and shift and v_key and (not alt)
        if dictate_combo and press_start is None:
            if dictate_hold_start is None:
                dictate_hold_start = now
            elif not dictate_active and (now - dictate_hold_start) >= dictate_hold_s:
                dictate_active = True
                if native_bridge is not None:
                    native_bridge.on_dictate_down()
                _post_json_fire_and_forget(
                    api_url,
                    "/v1/desktop/hotkey",
                    {
                        "event": "ptt_down",
                        "mode": "dictate",
                        "handled_natively": handled_natively,
                    },
                )
        else:
            dictate_hold_start = None
            if dictate_active:
                dictate_active = False
                if native_bridge is not None:
                    native_bridge.on_dictate_up()
                _post_json_fire_and_forget(
                    api_url,
                    "/v1/desktop/hotkey",
                    {
                        "event": "ptt_up",
                        "mode": "dictate",
                        "handled_natively": handled_natively,
                    },
                )

        stop_event.wait(poll_interval)


# ---------------------------------------------------------------------------
# Color & geometry helpers
# ---------------------------------------------------------------------------


def _hex_scale(color: str, factor: float, min_channel: int = 12) -> str:
    c = (color or "").strip().lstrip("#")
    if len(c) == 6:
        try:
            r = max(min_channel, min(255, int(int(c[0:2], 16) * factor)))
            g = max(min_channel, min(255, int(int(c[2:4], 16) * factor)))
            b = max(min_channel, min(255, int(int(c[4:6], 16) * factor)))
            return f"#{r:02x}{g:02x}{b:02x}"
        except ValueError:
            pass
    return "#0891b2"


def _hex_halo_color(color: str) -> str:
    """Return a darker halo shade for a hex color to give a crisp HUD glow effect."""
    return _hex_scale(color, 0.48, min_channel=12)


def _hex_blend(c1: str, c2: str, t: float) -> str:
    t = max(0.0, min(1.0, t))
    a = (c1 or "").strip().lstrip("#")
    b = (c2 or "").strip().lstrip("#")
    if len(a) == 6 and len(b) == 6:
        try:
            r = int(int(a[0:2], 16) * (1.0 - t) + int(b[0:2], 16) * t)
            g = int(int(a[2:4], 16) * (1.0 - t) + int(b[2:4], 16) * t)
            bl = int(int(a[4:6], 16) * (1.0 - t) + int(b[4:6], 16) * t)
            return f"#{max(2, min(255, r)):02x}{max(2, min(255, g)):02x}{max(2, min(255, bl)):02x}"
        except ValueError:
            pass
    return c1


def _safe_color(color: Any, default: str = "#22d3ee") -> str:
    if not color or not isinstance(color, str):
        return default
    c = color.strip()
    if c.startswith("#") and len(c) == 7:
        try:
            int(c[1:], 16)
            return c
        except ValueError:
            return default
    named = {
        "cyan": "#22d3ee",
        "amber": "#ffb020",
        "gold": "#ffb020",
        "orange": "#fb923c",
        "red": "#f87171",
        "green": "#34d399",
        "blue": "#38bdf8",
        "purple": "#a78bfa",
        "violet": "#a78bfa",
        "pink": "#fb7185",
        "yellow": "#facc15",
        "white": "#f8fafc",
    }
    return named.get(c.lower(), default)


def _draw_rounded_rect(
    canvas: Any,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    radius: float,
    **kwargs: Any,
) -> int:
    """Draw a smooth rounded rectangle on a tkinter Canvas."""
    r = max(2.0, min(float(radius), (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    pts = [
        x1 + r, y1,
        x1 + r, y1,
        x2 - r, y1,
        x2 - r, y1,
        x2, y1,
        x2, y1 + r,
        x2, y1 + r,
        x2, y2 - r,
        x2, y2 - r,
        x2, y2,
        x2 - r, y2,
        x2 - r, y2,
        x1 + r, y2,
        x1 + r, y2,
        x1, y2,
        x1, y2 - r,
        x1, y2 - r,
        x1, y1 + r,
        x1, y1 + r,
        x1, y1,
    ]
    return int(canvas.create_polygon(pts, smooth=True, **kwargs))


def _wrap_text_lines(text: str, max_chars: int, max_lines: int = 3) -> str:
    clean = " ".join(str(text or "").strip().split())
    if not clean:
        return ""
    lines = textwrap.wrap(clean, width=max(6, max_chars), break_long_words=True)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        if len(lines[-1]) > 3:
            lines[-1] = lines[-1][:-1].rstrip(" .,;:-") + "…"
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Always-Alive Floating Dynamic Jarvis Buddy Orb (`BuddyWindow`)
# ---------------------------------------------------------------------------


_BUDDY_PALETTES: Dict[str, Dict[str, Any]] = {
    "idle": {
        "primary": "#22d3ee",
        "secondary": "#ffb020",
        "halo": "#0c4a6e",
        "core": "#bae6fd",
        "badge": "",
        "outer_speed": 22.0,
        "inner_speed": -34.0,
        "orbit_speed": 0.85,
        "pulse_speed": 2.1,
    },
    "connecting": {
        "primary": "#38bdf8",
        "secondary": "#7dd3fc",
        "halo": "#0c4a6e",
        "core": "#e0f2fe",
        "badge": "CONECTANDO",
        "outer_speed": 48.0,
        "inner_speed": -62.0,
        "orbit_speed": 1.45,
        "pulse_speed": 4.0,
    },
    "listening": {
        "primary": "#22d3ee",
        "secondary": "#67e8f9",
        "halo": "#0e7490",
        "core": "#ecfeff",
        "badge": "OUVINDO",
        "outer_speed": 64.0,
        "inner_speed": -88.0,
        "orbit_speed": 2.05,
        "pulse_speed": 5.2,
    },
    "open_call": {
        "primary": "#22d3ee",
        "secondary": "#34d399",
        "halo": "#064e3b",
        "core": "#ecfeff",
        "badge": "EM CHAMADA",
        "outer_speed": 52.0,
        "inner_speed": -74.0,
        "orbit_speed": 1.8,
        "pulse_speed": 4.2,
    },
    "circling": {
        "primary": "#38bdf8",
        "secondary": "#22d3ee",
        "halo": "#0c4a6e",
        "core": "#e0f2fe",
        "badge": "CIRCULANDO",
        "outer_speed": 96.0,
        "inner_speed": -120.0,
        "orbit_speed": 2.8,
        "pulse_speed": 6.2,
    },
    "thinking": {
        "primary": "#ffb020",
        "secondary": "#fde047",
        "halo": "#78350f",
        "core": "#fef9c3",
        "badge": "PENSANDO",
        "outer_speed": 145.0,
        "inner_speed": -190.0,
        "orbit_speed": 3.2,
        "pulse_speed": 7.5,
    },
    "speaking": {
        "primary": "#22d3ee",
        "secondary": "#ffb020",
        "halo": "#0e7490",
        "core": "#fffbeb",
        "badge": "FALANDO",
        "outer_speed": 78.0,
        "inner_speed": -105.0,
        "orbit_speed": 2.4,
        "pulse_speed": 8.4,
    },
}


class BuddyWindow:
    """Dedicated 60 FPS per-pixel alpha Tony Stark Arc-Reactor Buddy Orb.

    Uses a GDI+ `LayeredWin32Window` (`PixelFormat32bppPARGB`) completely independent from
    `MarksOverlay` so clearing marks NEVER hides or interrupts it, with smooth fade-in/out
    and spring cursor physics across all monitors.
    """

    def __init__(self, root: Any, tk_mod: Any) -> None:
        self._root = root
        self._tk = tk_mod
        self.always_visible: bool = False
        self.visible: bool = False
        self.state: str = "idle"
        self._hwnd: int = 0
        self._auto_hide_at: float = 0.0
        self._opacity: float = 0.0
        self._fading_out: bool = False

        self._monitors: List[Dict[str, Any]] = get_monitors()
        self._last_mon_refresh: float = time.monotonic()

        mx, my = get_cursor_pos()
        ix, iy = self._compute_cursor_target(mx, my)
        self._x: float = float(ix)
        self._y: float = float(iy)
        self._vx: float = 0.0
        self._vy: float = 0.0
        self._last_win_pos: Tuple[int, int] = (ix, iy)

        self._nudge_target: Optional[Tuple[float, float]] = None
        self._nudge_until: float = 0.0
        self._excite_until: float = 0.0
        self._caption_text: str = ""
        self._caption_until: float = 0.0

        self._t0: float = time.monotonic()
        self._last_tick: float = self._t0
        self._outer_angle: float = 0.0
        self._inner_angle: float = 0.0
        self._orbit_phase: float = 0.0
        self._frame_count: int = 0

        self._layered: Optional[Any] = None
        self.win: Any = None
        self.canvas: Any = None

        if _GDIPLUS_AVAILABLE and LayeredWin32Window is not None:
            try:
                self._layered = LayeredWin32Window(
                    "OpenJarvis Buddy Orb", BUDDY_W, BUDDY_H, ix, iy
                )
                self._hwnd = int(self._layered.hwnd)
                self.render_to_surface(self._layered.surface, 0.0, 0.016)
                self._layered.hide()
                return
            except Exception:
                self._layered = None

        # Tk fallback if GDI+ runtime unavailable
        self.win = tk_mod.Toplevel(root)
        self.win.title("OpenJarvis Buddy Orb")
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.configure(bg=TRANSPARENT_BG)
        self.win.wm_attributes("-transparentcolor", TRANSPARENT_BG)
        self.win.geometry(f"{BUDDY_W}x{BUDDY_H}{ix:+d}{iy:+d}")
        self.canvas = tk_mod.Canvas(
            self.win,
            width=BUDDY_W,
            height=BUDDY_H,
            bg=TRANSPARENT_BG,
            highlightthickness=0,
            bd=0,
        )
        self.canvas.pack(fill=tk_mod.BOTH, expand=True)
        self._hwnd = _apply_click_through_window_styles(
            self.win, ix, iy, BUDDY_W, BUDDY_H, show=False
        )
        try:
            self.win.withdraw()
        except Exception:
            pass

    def destroy(self) -> None:
        if self._layered is not None:
            try:
                self._layered.destroy()
            except Exception:
                pass
            self._layered = None
        if self.win is not None:
            try:
                self.win.destroy()
            except Exception:
                pass
            self.win = None

    def _ensure_shown(self) -> None:
        was_visible = self.visible
        self.visible = True
        self._fading_out = False
        self._opacity = max(self._opacity, 0.12)
        if was_visible:
            return
        self._monitors = get_monitors()
        mx, my = get_cursor_pos()
        tx, ty = self._compute_cursor_target(mx, my)
        self._x, self._y = float(tx), float(ty)
        self._vx, self._vy = 0.0, 0.0
        self._last_win_pos = (tx, ty)
        if self._layered is not None:
            self._layered.left = tx
            self._layered.top = ty
            self.render_to_surface(self._layered.surface, time.monotonic() - self._t0, 0.016)
            self._layered.show()
            self._layered.present(master_alpha=int(round(self._opacity * 255)))
        elif self.win is not None:
            self.win.geometry(f"{BUDDY_W}x{BUDDY_H}{tx:+d}{ty:+d}")
            self.win.deiconify()
            self._hwnd = _apply_click_through_window_styles(
                self.win, tx, ty, BUDDY_W, BUDDY_H, show=True
            )

    def _hide_window(self, *, clear_caption: bool = False) -> None:
        self.visible = False
        self._fading_out = False
        self._opacity = 0.0
        self._auto_hide_at = 0.0
        self._nudge_target = None
        self._nudge_until = 0.0
        if clear_caption:
            self._caption_text = ""
            self._caption_until = 0.0
        if self._layered is not None:
            self._layered.hide()
        elif self.win is not None:
            try:
                self.win.withdraw()
            except Exception:
                pass

    def set_state(self, state: str) -> None:
        normalized = str(state or "idle").strip().lower()
        if normalized not in _BUDDY_PALETTES:
            normalized = "idle"
        self.state = normalized
        if normalized in (
            "connecting",
            "listening",
            "open_call",
            "circling",
            "thinking",
            "speaking",
        ):
            self._auto_hide_at = 0.0
            self._fading_out = False
            self._ensure_shown()
        elif not self.always_visible:
            if self.visible:
                now = time.monotonic()
                caption_tail = (
                    (self._caption_until + 0.4) if self._caption_until > 0.0 else 0.0
                )
                self._auto_hide_at = max(caption_tail, now + 2.0)
            else:
                self._auto_hide_at = 0.0

    def set_caption(self, text: str, done: bool = False) -> None:
        wrapped = _wrap_text_lines(str(text or ""), 36, max_lines=2)
        if not wrapped:
            self._caption_text = ""
            self._caption_until = 0.0
            return
        self._caption_text = wrapped
        self._caption_until = time.monotonic() + (4.2 if done else 12.0)
        self._ensure_shown()
        if done and self.state == "idle" and not self.always_visible:
            self._auto_hide_at = max(self._auto_hide_at, self._caption_until + 0.3)

    def set_visible(self, visible: Optional[bool]) -> None:
        if visible is False:
            self.always_visible = False
            self._hide_window(clear_caption=True)
        elif visible is True:
            self.always_visible = True
            self._auto_hide_at = 0.0
            self._fading_out = False
            self._ensure_shown()
        else:
            self.always_visible = not self.always_visible
            if self.always_visible:
                self._auto_hide_at = 0.0
                self._fading_out = False
                self._ensure_shown()
            else:
                self._hide_window(clear_caption=True)

    def nudge_toward(
        self,
        screen_x: Optional[int] = None,
        screen_y: Optional[int] = None,
        *,
        duration: float = 1.0,
    ) -> None:
        """Briefly excite the Buddy Orb and optionally glide near a drawn target."""
        now = time.monotonic()
        self._excite_until = max(self._excite_until, now + max(0.6, duration))
        if screen_x is not None and screen_y is not None:
            tx, ty = self._compute_cursor_target(int(screen_x), int(screen_y))
            self._nudge_target = (float(tx), float(ty))
            self._nudge_until = now + max(0.5, min(1.8, duration))
        self._ensure_shown()
        if self.state == "idle" and not self.always_visible:
            self._auto_hide_at = max(self._auto_hide_at, now + max(2.0, duration + 1.0))

    def _compute_cursor_target(self, mx: int, my: int) -> Tuple[int, int]:
        mon = _monitor_containing_point(mx, my, self._monitors)
        m_left = int(mon["left"])
        m_top = int(mon["top"])
        m_right = m_left + int(mon["width"])
        m_bottom = m_top + int(mon["height"])

        tx = mx - 50
        ty = my - 10
        if tx + BUDDY_W > m_right - 8:
            tx = mx - 230
        if ty + BUDDY_H > m_bottom - 8:
            ty = my - BUDDY_H - 8

        tx = max(m_left + 4, min(m_right - BUDDY_W - 4, tx))
        ty = max(m_top + 4, min(m_bottom - BUDDY_H - 4, ty))
        return (int(tx), int(ty))

    def tick(self) -> None:
        now = time.monotonic()
        dt = min(0.05, max(0.006, now - self._last_tick))
        self._last_tick = now
        self._frame_count += 1

        if not self.visible:
            return

        if not self.always_visible and self.state == "idle":
            if (
                self._auto_hide_at > 0.0
                and now >= self._auto_hide_at
                and now >= self._caption_until
                and now >= self._excite_until
            ):
                self._fading_out = True
            elif (
                self._auto_hide_at <= 0.0
                and now >= self._caption_until
                and now >= self._excite_until
            ):
                self._auto_hide_at = now + 2.0

        if self._fading_out:
            self._opacity = max(0.0, self._opacity - (dt / 0.26))
            if self._opacity <= 0.02:
                self._hide_window(clear_caption=False)
                return
        else:
            self._opacity = min(1.0, self._opacity + (dt / 0.18))

        if now - self._last_mon_refresh > 1.5:
            self._monitors = get_monitors()
            self._last_mon_refresh = now

        if self._nudge_target is not None and now < self._nudge_until:
            tx, ty = self._nudge_target
        else:
            self._nudge_target = None
            mx, my = get_cursor_pos()
            tx, ty = self._compute_cursor_target(mx, my)

        # Spring-damped follower (smooth, responsive, zero jitter at 60 FPS)
        stiffness = 86.0
        damping = 15.2
        ax = (tx - self._x) * stiffness - self._vx * damping
        ay = (ty - self._y) * stiffness - self._vy * damping
        self._vx += ax * dt
        self._vy += ay * dt
        self._x += self._vx * dt
        self._y += self._vy * dt

        ix = int(round(self._x))
        iy = int(round(self._y))
        elapsed = now - self._t0

        if self._layered is not None:
            self._layered.left = ix
            self._layered.top = iy
            self.render_to_surface(self._layered.surface, elapsed, dt)
            self._layered.present(master_alpha=int(round(self._opacity * 255)))
            if self._hwnd and (self._frame_count % 45 == 0):
                _user32.SetWindowPos(
                    self._hwnd,
                    HWND_TOPMOST,
                    ix,
                    iy,
                    0,
                    0,
                    SWP_NOSIZE | SWP_NOACTIVATE,
                )
            self._last_win_pos = (ix, iy)
        elif self.win is not None and (
            (ix, iy) != self._last_win_pos or (self._frame_count % 45 == 0)
        ):
            _user32.SetWindowPos(
                self._hwnd,
                HWND_TOPMOST,
                ix,
                iy,
                0,
                0,
                SWP_NOSIZE | SWP_NOACTIVATE,
            )
            self._last_win_pos = (ix, iy)

    def render_to_surface(
        self, surf: Any, t: float, dt: float
    ) -> None:
        """Render one 60 FPS anti-aliased per-pixel alpha Buddy Orb frame onto a `LayeredSurface`."""
        surf.clear(0)

        pal = _BUDDY_PALETTES.get(self.state, _BUDDY_PALETTES["idle"])
        now = time.monotonic()
        excited = now < self._excite_until
        boost = 1.65 if excited else 1.0

        primary = pal["primary"]
        secondary = pal["secondary"]
        core_col = pal["core"]
        badge_text = pal["badge"]

        self._outer_angle = (self._outer_angle + pal["outer_speed"] * boost * dt) % 360.0
        self._inner_angle = (self._inner_angle + pal["inner_speed"] * boost * dt) % 360.0
        self._orbit_phase += pal["orbit_speed"] * boost * dt

        cx = float(BUDDY_CX)
        cy = float(BUDDY_CY)
        breath = math.sin(t * pal["pulse_speed"])

        # 0) Soft translucent radial plasma aura behind the whole orb
        aura_alpha = 72 if self.state == "idle" else 115
        surf.fill_radial_glow(
            cx,
            cy,
            60.0 + breath * 3.5,
            hex_to_argb(primary, aura_alpha),
            0,
        )

        # 1) State-specific outer aura / waves
        if self.state in ("listening", "open_call", "circling") or excited:
            for idx in range(2):
                p = (t * 0.95 + idx * 0.5) % 1.0
                rr = 36.0 + p * 30.0
                fade_a = max(10, int(195 * (1.0 - p)))
                col_hex = secondary if (self.state == "open_call" and idx == 1) else primary
                surf.draw_ellipse(
                    cx,
                    cy,
                    rr,
                    rr,
                    hex_to_argb(col_hex, fade_a),
                    width=max(1.1, 2.8 * (1.0 - p)),
                )
        elif self.state == "speaking":
            p = (t * 1.6) % 1.0
            rr = 40.0 + p * 24.0
            surf.draw_ellipse(
                cx,
                cy,
                rr,
                rr,
                hex_to_argb(secondary, max(12, int(205 * (1.0 - p)))),
                width=2.2,
            )
            num_bars = 16
            for i in range(num_bars):
                ang = (i / num_bars) * math.tau + t * 0.6
                amp = 4.0 + 10.5 * abs(
                    math.sin(t * 9.5 + i * 0.85) * math.cos(t * 5.2 - i * 0.45)
                )
                r0 = 47.0
                r1 = r0 + amp
                bar_col = primary if (i % 2 == 0) else secondary
                surf.draw_line(
                    cx + math.cos(ang) * r0,
                    cy + math.sin(ang) * r0,
                    cx + math.cos(ang) * r1,
                    cy + math.sin(ang) * r1,
                    hex_to_argb(bar_col, 235),
                    width=2.3,
                )
        elif self.state == "thinking":
            for i in range(8):
                ang = math.radians(self._outer_angle * 1.4 + i * 45.0)
                spark_len = 5.0 + 9.0 * (0.5 + 0.5 * math.sin(t * 13.0 + i * 1.7))
                r0 = 46.0
                r1 = r0 + spark_len
                surf.draw_line(
                    cx + math.cos(ang) * r0,
                    cy + math.sin(ang) * r0,
                    cx + math.cos(ang) * r1,
                    cy + math.sin(ang) * r1,
                    hex_to_argb(secondary if i % 2 == 0 else primary, 235),
                    width=2.2,
                )
        elif self.state == "connecting":
            rr = 50.0 + breath * 4.0
            surf.draw_ellipse(
                cx,
                cy,
                rr,
                rr,
                hex_to_argb(primary, 155),
                width=1.8,
                dash=True,
            )

        # 2) Outer rotating segmented telemetry ring (r = 43)
        r_out = 43.0
        for i in range(6):
            start = (self._outer_angle + i * 60.0) % 360.0
            seg_col = primary if (i % 2 == 0 or self.state != "idle") else secondary
            surf.draw_arc(
                cx,
                cy,
                r_out,
                start,
                36.0,
                hex_to_argb(seg_col, 230),
                width=2.4,
            )

        # 3) Middle counter-rotating bright arc brackets (r = 34)
        r_mid = 34.0
        for i in range(3):
            start = (self._inner_angle + i * 120.0) % 360.0
            col_use = primary if i != 1 else secondary
            surf.draw_arc(cx, cy, r_mid, start, 66.0, hex_to_argb(col_use, 85), width=6.2)
            surf.draw_arc(cx, cy, r_mid, start, 66.0, hex_to_argb(col_use, 245), width=2.8)

        # 4) Translucent frosted dark-glass backing disc
        r_disc = 27.0
        surf.fill_ellipse(cx, cy, r_disc, r_disc, argb(218, 7, 20, 38))
        surf.draw_ellipse(cx, cy, r_disc, r_disc, hex_to_argb(primary, 130), width=1.4)

        # 5) 6 Orbiting glowing neural energy nodes + translucent synapse lines
        node_pts: List[Tuple[float, float, str]] = []
        for i in range(6):
            ang = self._orbit_phase + i * (math.tau / 6.0)
            tilt = 0.55 if (i % 2 == 0) else -0.55
            rad = 21.0 + 3.0 * math.sin(t * 2.5 + i * 1.1)
            lx = math.cos(ang) * rad
            ly = math.sin(ang) * rad * 0.72
            nx = cx + lx * math.cos(tilt) - ly * math.sin(tilt)
            ny = cy + lx * math.sin(tilt) + ly * math.cos(tilt)
            ncol = primary if (i % 2 == 0) else secondary
            node_pts.append((nx, ny, ncol))

        for i, (nx, ny, _ncol) in enumerate(node_pts):
            surf.draw_line(cx, cy, nx, ny, argb(125, 34, 150, 200), width=1.1)
            nx2, ny2, _ = node_pts[(i + 1) % len(node_pts)]
            surf.draw_line(nx, ny, nx2, ny2, argb(110, 56, 189, 248), width=1.0)

        for nx, ny, ncol in node_pts:
            surf.fill_radial_glow(nx, ny, 5.5, hex_to_argb(ncol, 180), 0)
            surf.fill_ellipse(nx, ny, 2.3, 2.3, hex_to_argb(ncol, 250))

        # 6) Pulsing luminous Arc-Reactor neural core
        core_r = 11.5 + breath * (2.6 if self.state != "idle" else 1.5)
        surf.fill_radial_glow(cx, cy, core_r + 7.0, hex_to_argb(primary, 150), 0)
        surf.fill_ellipse(cx, cy, core_r, core_r, hex_to_argb(primary, 175))
        surf.draw_ellipse(cx, cy, core_r, core_r, hex_to_argb(primary, 245), width=1.8)

        tri_pts: List[Tuple[float, float]] = []
        tri_r = max(4.5, core_r * 0.56)
        tri_base = math.radians(-self._outer_angle * 0.8)
        for k in range(3):
            a = tri_base + k * (math.tau / 3.0)
            tri_pts.append((cx + math.cos(a) * tri_r, cy + math.sin(a) * tri_r))
        surf.draw_polyline(tri_pts, hex_to_argb(core_col, 235), width=1.4, closed=True)

        inner_r = max(3.5, core_r * 0.38)
        surf.fill_ellipse(cx, cy, inner_r, inner_r, hex_to_argb(core_col, 255))

        # 7) Translucent state badge pill (shown during active states)
        if badge_text:
            by = 148.0
            mw, _mh = surf.measure_text(badge_text, "Consolas", 8.0, True)
            bw = max(86.0, mw + 30.0)
            bh = 22.0
            bx1 = cx - bw / 2.0
            by1 = by - bh / 2.0
            bx2 = cx + bw / 2.0
            by2 = by + bh / 2.0
            surf.fill_rounded_rect(
                bx1 - 1.5,
                by1 - 1.5,
                bx2 + 1.5,
                by2 + 1.5,
                11.0,
                0,
                stroke_argb=hex_to_argb(primary, 75),
                stroke_width=3.5,
            )
            surf.fill_rounded_rect(
                bx1,
                by1,
                bx2,
                by2,
                10.0,
                argb(218, 7, 20, 38),
                stroke_argb=hex_to_argb(primary, 225),
                stroke_width=1.5,
            )
            dot_x = bx1 + 11.0
            dot_hex = secondary if (int(t * 4) % 2 == 0) else primary
            surf.fill_ellipse(dot_x, by, 3.2, 3.2, hex_to_argb(dot_hex, 255))
            surf.draw_text(
                badge_text,
                cx + 5.0,
                by,
                hex_to_argb(core_col, 255),
                font_family="Consolas",
                size_pt=8.0,
                bold=True,
                align="center",
                valign="center",
            )

        # 8) Floating translucent caption pill below the orb
        if self._caption_text:
            if now < self._caption_until:
                cap_lines = self._caption_text.split("\n")
                max_len = max((len(ln) for ln in cap_lines), default=1)
                cap_w = max(120.0, min(float(BUDDY_W - 12), max_len * 7.2 + 28.0))
                cap_h = 26.0 if len(cap_lines) == 1 else 42.0
                cap_y = 194.0
                cx1 = cx - cap_w / 2.0
                cy1 = cap_y - cap_h / 2.0
                cx2 = cx + cap_w / 2.0
                cy2 = cap_y + cap_h / 2.0
                surf.fill_rounded_rect(
                    cx1 - 1.5,
                    cy1 - 1.5,
                    cx2 + 1.5,
                    cy2 + 1.5,
                    11.0,
                    0,
                    stroke_argb=argb(85, 34, 211, 238),
                    stroke_width=3.5,
                )
                surf.fill_rounded_rect(
                    cx1,
                    cy1,
                    cx2,
                    cy2,
                    10.0,
                    argb(226, 7, 20, 38),
                    stroke_argb=argb(215, 34, 211, 238),
                    stroke_width=1.4,
                )
                surf.draw_text(
                    self._caption_text,
                    cx,
                    cap_y,
                    argb(255, 241, 245, 249),
                    font_family="Segoe UI",
                    size_pt=8.5,
                    bold=True,
                    align="center",
                    valign="center",
                    max_width=cap_w - 14.0,
                    max_height=cap_h - 4.0,
                )
            else:
                self._caption_text = ""


# ---------------------------------------------------------------------------
# Click-Through Screen Marks & Structured Diagrams Overlay (`MarksOverlay`)
# ---------------------------------------------------------------------------


_MINDMAP_PALETTE = [
    "#22d3ee",
    "#ffb020",
    "#34d399",
    "#a78bfa",
    "#fb7185",
    "#38bdf8",
]


class MarksOverlay:
    """Monitor-sized 60 FPS per-pixel alpha GDI+ overlay for marks, spotlights, ink trails, click pulses, and diagrams.

    Completely independent from `BuddyWindow` so clearing marks NEVER hides the
    floating Jarvis Buddy Orb.
    """

    def __init__(self, root: Any, tk_mod: Any) -> None:
        self._root = root
        self._tk = tk_mod
        self._clear_after_id: Optional[str] = None
        self._visible: bool = False
        self._has_static_content: bool = False
        self._monitor_rect: Optional[Tuple[int, int, int, int]] = None
        self._pulse_seq: int = 0
        self._active_pulses: List[Dict[str, Any]] = []

        self._static_shapes: List[Dict[str, Any]] = []
        self._static_diagram: Optional[Dict[str, Any]] = None

        self._ink_points: List[Tuple[float, float]] = []
        self._ink_closed: bool = False
        self._ink_fade_start: float = 0.0
        self._ink_fade_duration: float = 1.1
        self._dirty: bool = False

        self._layered: Optional[Any] = None
        self.win: Any = None
        self.canvas: Any = None

    def destroy(self) -> None:
        if self._layered is not None:
            try:
                self._layered.destroy()
            except Exception:
                pass
            self._layered = None

    def clear(self) -> None:
        """Erase all screen marks, diagrams, ink trails, and pulses (Buddy remains alive)."""
        if self._clear_after_id is not None:
            try:
                self._root.after_cancel(self._clear_after_id)
            except Exception:
                pass
            self._clear_after_id = None
        self._active_pulses.clear()
        self._static_shapes.clear()
        self._static_diagram = None
        self._ink_points.clear()
        self._ink_closed = False
        self._ink_fade_start = 0.0
        self._has_static_content = False
        self._dirty = False
        if self._visible:
            self._visible = False
            if self._layered is not None:
                self._layered.hide()

    def _resolve_monitor(self, event: Dict[str, Any]) -> Tuple[int, int, int, int]:
        mon = event.get("monitor")
        if not isinstance(mon, dict) or not all(
            k in mon for k in ("left", "top", "width", "height")
        ):
            mon = get_monitors()[0]
        return (
            int(mon["left"]),
            int(mon["top"]),
            max(100, int(mon["width"])),
            max(100, int(mon["height"])),
        )

    def _ensure_window_on_monitor(
        self, rect: Tuple[int, int, int, int], *, clear_static: bool
    ) -> None:
        left, top, width, height = rect
        same_monitor = self._monitor_rect == rect
        if clear_static or (self._monitor_rect is not None and not same_monitor):
            self._static_shapes.clear()
            self._static_diagram = None
            self._has_static_content = False
            if self._monitor_rect is not None and not same_monitor:
                self._active_pulses.clear()
                self._ink_points.clear()
                self._ink_closed = False
                self._ink_fade_start = 0.0

        self._monitor_rect = rect
        if _GDIPLUS_AVAILABLE and LayeredWin32Window is not None:
            if self._layered is None:
                self._layered = LayeredWin32Window(
                    "OpenJarvis HUD Marks Overlay", width, height, left, top
                )
            elif not same_monitor:
                self._layered.move_resize(left, top, width, height)
            if not self._visible:
                self._layered.show()
                self._visible = True
        self._dirty = True

    def _schedule_static_clear(self, duration: float) -> None:
        if self._clear_after_id is not None:
            try:
                self._root.after_cancel(self._clear_after_id)
            except Exception:
                pass
            self._clear_after_id = None

        if duration == 0.0:
            # Indefinite: stays on screen until explicit `action == "clear"`
            return
        clamped = max(0.5, min(120.0, duration))
        self._clear_after_id = self._root.after(
            int(clamped * 1000), self._clear_static_only
        )

    def _clear_static_only(self) -> None:
        self._clear_after_id = None
        self._static_shapes.clear()
        self._static_diagram = None
        self._has_static_content = False
        self._dirty = True
        if (not self._active_pulses) and (not self._ink_points) and self._visible:
            self._visible = False
            if self._layered is not None:
                self._layered.hide()

    def _px(
        self, nx: Any, ny: Any, width: int, height: int
    ) -> Tuple[int, int]:
        try:
            fx = max(0.0, min(1000.0, float(nx)))
        except (TypeError, ValueError):
            fx = 500.0
        try:
            fy = max(0.0, min(1000.0, float(ny)))
        except (TypeError, ValueError):
            fy = 500.0
        return (
            int(round((fx / 1000.0) * (width - 1))),
            int(round((fy / 1000.0) * (height - 1))),
        )

    def _draw_badge(
        self,
        surf: Any,
        cx: float,
        cy: float,
        text: str,
        color: str,
        width: int,
        height: int,
        *,
        font_size: int = 10,
        alpha: int = 240,
    ) -> None:
        if not text or surf is None:
            return
        mw, mh = surf.measure_text(text, "Consolas", float(font_size), True)
        pad_x = 11.0
        pad_y = 5.0
        bw = max(44.0, mw + pad_x * 2.0)
        bh = max(24.0, mh + pad_y * 2.0)

        half_w = bw * 0.5 + 8.0
        half_h = bh * 0.5 + 8.0
        clamped_x = max(half_w, min(float(width) - half_w, float(cx)))
        clamped_y = max(half_h, min(float(height) - half_h, float(cy)))

        x1 = clamped_x - bw * 0.5
        y1 = clamped_y - bh * 0.5
        x2 = clamped_x + bw * 0.5
        y2 = clamped_y + bh * 0.5

        a = max(0, min(255, int(alpha)))
        surf.fill_rounded_rect(
            x1 - 2.0,
            y1 - 2.0,
            x2 + 2.0,
            y2 + 2.0,
            8.0,
            0,
            stroke_argb=hex_to_argb(color, int(a * 0.35)),
            stroke_width=3.0,
        )
        surf.fill_rounded_rect(
            x1,
            y1,
            x2,
            y2,
            7.0,
            argb(int(a * 0.90), 8, 18, 34),
            stroke_argb=hex_to_argb(color, a),
            stroke_width=1.8,
        )
        surf.draw_text(
            text,
            clamped_x,
            clamped_y,
            hex_to_argb(color, a),
            font_family="Consolas",
            size_pt=float(font_size),
            bold=True,
            align="center",
            valign="center",
        )

    # ------------------------------------------------------------------
    # Live Hold & Circle ink trail
    # ------------------------------------------------------------------

    def set_ink_trail(
        self,
        points_screen: Sequence[Any],
        closed: bool = False,
        monitor: Optional[Dict[str, Any]] = None,
    ) -> None:
        pts: List[Tuple[float, float]] = []
        for p in points_screen or ():
            if isinstance(p, (list, tuple)) and len(p) >= 2:
                try:
                    pts.append((float(p[0]), float(p[1])))
                except (TypeError, ValueError):
                    continue
        if len(pts) < 2:
            return

        if isinstance(monitor, dict) and all(
            k in monitor for k in ("left", "top", "width", "height")
        ):
            rect = (
                int(monitor["left"]),
                int(monitor["top"]),
                max(100, int(monitor["width"])),
                max(100, int(monitor["height"])),
            )
        elif self._monitor_rect is not None:
            rect = self._monitor_rect
        else:
            mon = _monitor_containing_point(
                int(pts[0][0]), int(pts[0][1]), get_monitors()
            )
            rect = (
                int(mon["left"]),
                int(mon["top"]),
                max(100, int(mon["width"])),
                max(100, int(mon["height"])),
            )

        self._ensure_window_on_monitor(rect, clear_static=False)
        self._ink_points = pts
        self._ink_closed = bool(closed)
        self._ink_fade_start = 0.0
        self._dirty = True

    def fade_ink_trail(self, duration: float = 1.1) -> None:
        if not self._ink_points:
            return
        self._ink_fade_start = time.monotonic()
        self._ink_fade_duration = max(0.15, float(duration))
        self._dirty = True

    # ------------------------------------------------------------------
    # Animated click pulses & composited 60 FPS GDI+ rendering
    # ------------------------------------------------------------------

    def add_click_pulse(
        self,
        event: Dict[str, Any],
        shape_override: Optional[Dict[str, Any]] = None,
    ) -> Optional[Tuple[int, int]]:
        rect = self._resolve_monitor(event)
        left, top, width, height = rect
        src = shape_override if isinstance(shape_override, dict) else event
        x, y = self._px(src.get("x", 500), src.get("y", 500), width, height)
        color = _safe_color(src.get("color"), "#22d3ee")
        label = str(src.get("label", "") or "").strip()

        self._ensure_window_on_monitor(rect, clear_static=False)
        self._pulse_seq += 1
        now = time.monotonic()
        dur = 0.9
        try:
            if "duration" in event and float(event["duration"]) > 0:
                dur = max(0.4, min(2.5, float(event["duration"])))
        except (TypeError, ValueError):
            pass

        self._active_pulses.append(
            {
                "id": self._pulse_seq,
                "x": x,
                "y": y,
                "color": color,
                "label": label,
                "width": width,
                "height": height,
                "start": now,
                "duration": dur,
            }
        )
        self._dirty = True
        return (left + x, top + y)

    def _draw_pulses_gdip(self, surf: Any, now: float) -> None:
        for pulse in self._active_pulses:
            progress = max(
                0.0, min(1.0, (now - pulse["start"]) / max(0.2, pulse["duration"]))
            )
            x = float(pulse["x"])
            y = float(pulse["y"])
            color = pulse["color"]
            alpha = max(10, int(235 * (1.0 - progress)))

            surf.fill_radial_glow(
                x,
                y,
                18.0 + progress * 24.0,
                hex_to_argb(color, int(90 * (1.0 - progress))),
                0,
            )
            r1 = 10.0 + progress * 44.0
            w1 = max(1.2, 3.6 * (1.0 - progress))
            surf.draw_ellipse(x, y, r1, r1, hex_to_argb(color, alpha), width=w1)

            if progress > 0.16:
                p2 = (progress - 0.16) / 0.84
                r2 = 8.0 + p2 * 30.0
                a2 = max(8, int(210 * (1.0 - p2)))
                surf.draw_ellipse(
                    x, y, r2, r2, hex_to_argb(color, a2), width=max(1.0, 2.2 * (1.0 - p2))
                )

            if progress < 0.65:
                k = 1.0 - (progress / 0.65)
                arm = 10.0 + 10.0 * k
                gap = 4.0 + 3.0 * (1.0 - k)
                ka = max(15, int(245 * k))
                col_k = hex_to_argb(color, ka)
                surf.draw_line(x - arm, y, x - gap, y, col_k, width=2.2)
                surf.draw_line(x + gap, y, x + arm, y, col_k, width=2.2)
                surf.draw_line(x, y - arm, x, y - gap, col_k, width=2.2)
                surf.draw_line(x, y + gap, x, y + arm, col_k, width=2.2)
                dot_r = max(2.0, 5.0 * k)
                surf.fill_ellipse(x, y, dot_r, dot_r, argb(ka, 248, 250, 252))

            if pulse["label"] and progress < 0.85:
                by = y - 34.0 if y > 60.0 else y + 34.0
                self._draw_badge(
                    surf,
                    x,
                    by,
                    pulse["label"],
                    color,
                    pulse["width"],
                    pulse["height"],
                    font_size=10,
                    alpha=max(20, int(240 * (1.0 - progress / 0.85))),
                )

    def _draw_ink_gdip(self, surf: Any, left: int, top: int, now: float) -> None:
        if len(self._ink_points) < 2:
            return
        fade_k = 1.0
        if self._ink_fade_start > 0.0:
            fade_k = max(
                0.0,
                1.0
                - (now - self._ink_fade_start) / max(0.15, self._ink_fade_duration),
            )
        if fade_k <= 0.02:
            return

        local_pts = [(float(px) - left, float(py) - top) for px, py in self._ink_points]
        if self._ink_closed and len(local_pts) >= 3:
            surf.fill_polygon(local_pts, hex_to_argb("#22d3ee", int(36 * fade_k)))
        surf.draw_curve(local_pts, hex_to_argb("#0891b2", int(115 * fade_k)), width=10.5)
        surf.draw_curve(local_pts, hex_to_argb("#22d3ee", int(245 * fade_k)), width=3.5)
        surf.draw_curve(local_pts, argb(int(215 * fade_k), 224, 242, 254), width=1.4)

    def render_to_surface(
        self,
        surf: Any,
        width: int,
        height: int,
        left: int = 0,
        top: int = 0,
        now: Optional[float] = None,
    ) -> None:
        """Render active spotlights, diagrams, shapes, ink trails, and pulses onto a `LayeredSurface`."""
        ts = time.monotonic() if now is None else float(now)
        surf.clear(0)

        spotlights = [
            s
            for s in self._static_shapes
            if str(s.get("type", "")).strip().lower() == "spotlight"
        ]
        other_shapes = [
            s
            for s in self._static_shapes
            if str(s.get("type", "")).strip().lower() != "spotlight"
        ]

        if spotlights:
            self._render_shapes_gdip(surf, spotlights, left, top, width, height)
        if isinstance(self._static_diagram, dict) and self._static_diagram:
            self._render_diagram_gdip(surf, self._static_diagram, width, height)
        if other_shapes:
            self._render_shapes_gdip(surf, other_shapes, left, top, width, height)
        if self._ink_points:
            self._draw_ink_gdip(surf, left, top, ts)
        if self._active_pulses:
            self._draw_pulses_gdip(surf, ts)

    def tick_animations(self) -> None:
        now = time.monotonic()

        if self._active_pulses:
            self._active_pulses = [
                p
                for p in self._active_pulses
                if ((now - p["start"]) / max(0.2, p["duration"])) < 1.0
            ]
            self._dirty = True

        if self._ink_fade_start > 0.0:
            if (now - self._ink_fade_start) >= self._ink_fade_duration:
                self._ink_points.clear()
                self._ink_closed = False
                self._ink_fade_start = 0.0
            self._dirty = True

        nothing_visible = (
            (not self._has_static_content)
            and (not self._active_pulses)
            and (not self._ink_points)
        )
        if nothing_visible:
            if self._visible:
                self._visible = False
                if self._layered is not None:
                    self._layered.hide()
            self._dirty = False
            return

        if not self._dirty or self._layered is None or self._monitor_rect is None:
            return

        left, top, width, height = self._monitor_rect
        self.render_to_surface(self._layered.surface, width, height, left, top, now=now)
        self._layered.present(master_alpha=255)
        self._dirty = False

    # ------------------------------------------------------------------
    # Draw & Diagram entrypoints
    # ------------------------------------------------------------------

    def render_event(self, event: Dict[str, Any]) -> Optional[Tuple[int, int]]:
        """Render `draw`, `diagram`, or `click_pulse` event.

        Returns optional `(screen_x, screen_y)` anchor to nudge the Buddy Orb.
        """
        action = str(event.get("action", "draw")).strip().lower()
        if action == "click_pulse":
            return self.add_click_pulse(event)

        rect = self._resolve_monitor(event)
        left, top, width, height = rect
        append = bool(event.get("append", False))

        shapes = event.get("shapes")
        if not isinstance(shapes, list):
            shapes = []

        diagram = event.get("diagram")
        if action == "diagram" and not isinstance(diagram, dict):
            if any(k in event for k in ("kind", "nodes", "branches", "items", "bars")):
                diagram = event

        pulse_shapes = [
            s
            for s in shapes
            if isinstance(s, dict)
            and str(s.get("type", "")).strip().lower() == "click_pulse"
        ]
        static_shapes = [
            s
            for s in shapes
            if isinstance(s, dict)
            and str(s.get("type", "")).strip().lower() != "click_pulse"
        ]

        has_diagram = isinstance(diagram, dict) and bool(diagram)
        if not static_shapes and not has_diagram and not pulse_shapes:
            return None

        if pulse_shapes and not static_shapes and not has_diagram and append:
            anchor: Optional[Tuple[int, int]] = None
            for ps in pulse_shapes:
                anchor = self.add_click_pulse(event, shape_override=ps) or anchor
            return anchor

        self._ensure_window_on_monitor(rect, clear_static=(not append))

        anchor_pt: Optional[Tuple[int, int]] = None
        if has_diagram and isinstance(diagram, dict):
            self._static_diagram = dict(diagram)
            self._has_static_content = True

        if static_shapes:
            if append:
                self._static_shapes.extend(static_shapes)
            else:
                self._static_shapes = list(static_shapes)
            self._has_static_content = True
            first = static_shapes[0]
            fx, fy = self._px(first.get("x", 500), first.get("y", 500), width, height)
            anchor_pt = (left + fx, top + fy)

        for ps in pulse_shapes:
            p_anchor = self.add_click_pulse(event, shape_override=ps)
            if anchor_pt is None:
                anchor_pt = p_anchor

        if static_shapes or has_diagram:
            default_dur = 30.0 if has_diagram else 12.0
            raw_dur = event.get("duration", default_dur)
            try:
                duration = float(raw_dur)
            except (TypeError, ValueError):
                duration = default_dur
            self._schedule_static_clear(0.0 if duration <= 0.0 else duration)

        self._dirty = True
        self.tick_animations()
        return anchor_pt

    # ------------------------------------------------------------------
    # Screen Mark Shapes Renderer
    # ------------------------------------------------------------------

    def _render_shapes_gdip(
        self,
        surf: Any,
        shapes: List[Dict[str, Any]],
        left: int,
        top: int,
        width: int,
        height: int,
    ) -> Optional[Tuple[int, int]]:
        scale_unit = min(width, height) / 1000.0
        first_anchor: Optional[Tuple[int, int]] = None

        for shape in shapes:
            stype = str(shape.get("type", "circle")).strip().lower()
            default_col = "#22d3ee"
            if stype == "check":
                default_col = "#34d399"
            elif stype == "cross":
                default_col = "#f87171"
            color = _safe_color(shape.get("color"), default_col)
            col_argb = hex_to_argb(color, 250)
            halo_argb = hex_to_argb(color, 92)
            label = str(shape.get("label", "") or "").strip()
            x_i, y_i = self._px(shape.get("x", 500), shape.get("y", 500), width, height)
            x, y = float(x_i), float(y_i)

            if first_anchor is None:
                first_anchor = (left + x_i, top + y_i)

            if stype == "spotlight":
                if "x2" in shape and "y2" in shape:
                    x2_i, y2_i = self._px(shape["x2"], shape["y2"], width, height)
                    sx1, sx2 = min(x, float(x2_i)), max(x, float(x2_i))
                    sy1, sy2 = min(y, float(y2_i)), max(y, float(y2_i))
                else:
                    try:
                        raw_r = float(shape.get("radius", 65.0))
                    except (TypeError, ValueError):
                        raw_r = 65.0
                    half = max(24.0, raw_r * scale_unit)
                    sx1, sy1 = max(2.0, x - half), max(2.0, y - half)
                    sx2, sy2 = min(width - 2.0, x + half), min(height - 2.0, y + half)
                surf.draw_spotlight(
                    sx1, sy1, sx2, sy2, radius=14.0, dim_alpha=148, glow_hex=color
                )
                if label:
                    badge_y = sy1 - 24.0 if sy1 > 52.0 else sy2 + 24.0
                    self._draw_badge(
                        surf, (sx1 + sx2) * 0.5, badge_y, label, color, width, height
                    )

            elif stype == "circle":
                try:
                    raw_r = float(shape.get("radius", 36.0))
                except (TypeError, ValueError):
                    raw_r = 36.0
                r = max(14.0, max(10.0, min(220.0, raw_r)) * scale_unit)
                surf.draw_ellipse(
                    x, y, r + 9.0, r + 9.0, hex_to_argb(color, 130), width=2.0, dash=True
                )
                surf.draw_ellipse(x, y, r, r, halo_argb, width=6.5)
                surf.draw_ellipse(x, y, r, r, col_argb, width=3.0)
                if r >= 22.0:
                    surf.draw_ellipse(
                        x, y, r - 7.0, r - 7.0, hex_to_argb(color, 110), width=1.2
                    )
                tick = max(6.0, r * 0.25)
                surf.draw_line(x - r - 12.0, y, x - r - 12.0 + tick, y, col_argb, width=2.2)
                surf.draw_line(x + r + 12.0 - tick, y, x + r + 12.0, y, col_argb, width=2.2)
                surf.draw_line(x, y - r - 12.0, x, y - r - 12.0 + tick, col_argb, width=2.2)
                surf.draw_line(x, y + r + 12.0 - tick, x, y + r + 12.0, col_argb, width=2.2)
                surf.fill_ellipse(x, y, 3.2, 3.2, col_argb)
                if label:
                    badge_y = y - r - 28.0 if y > r + 52.0 else y + r + 28.0
                    self._draw_badge(surf, x, badge_y, label, color, width, height)

            elif stype == "ring":
                try:
                    raw_r = float(shape.get("radius", 40.0))
                except (TypeError, ValueError):
                    raw_r = 40.0
                r = max(14.0, max(10.0, min(240.0, raw_r)) * scale_unit)
                surf.draw_ellipse(x, y, r, r, halo_argb, width=7.5)
                surf.draw_ellipse(x, y, r, r, col_argb, width=3.0)
                if label:
                    badge_y = y - r - 24.0 if y > r + 48.0 else y + r + 24.0
                    self._draw_badge(surf, x, badge_y, label, color, width, height)

            elif stype == "arrow":
                if "x2" in shape and "y2" in shape:
                    x2_i, y2_i = self._px(shape["x2"], shape["y2"], width, height)
                    x2, y2 = float(x2_i), float(y2_i)
                else:
                    ox = 90.0 if x < width * 0.5 else -90.0
                    oy = -80.0 if y > height * 0.5 else 80.0
                    x2, y2 = x, y
                    x = max(10.0, min(width - 10.0, x + ox))
                    y = max(10.0, min(height - 10.0, y + oy))

                dx, dy = x2 - x, y2 - y
                dist = math.hypot(dx, dy)
                tx, ty = x2, y2
                if dist > 48.0:
                    tx = x2 - (dx / dist) * 16.0
                    ty = y2 - (dy / dist) * 16.0
                surf.draw_arrow(x, y, tx, ty, col_argb, width=3.2, halo_argb=halo_argb)
                if label:
                    self._draw_badge(surf, x, y - 20.0, label, color, width, height)

            elif stype in ("line", "curve"):
                raw_pts = shape.get("points")
                pts: List[Tuple[float, float]] = []
                if isinstance(raw_pts, list) and len(raw_pts) >= 2:
                    for pt in raw_pts:
                        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                            px_i, py_i = self._px(pt[0], pt[1], width, height)
                            pts.append((float(px_i), float(py_i)))
                elif "x2" in shape and "y2" in shape:
                    x2_i, y2_i = self._px(shape["x2"], shape["y2"], width, height)
                    pts = [(x, y), (float(x2_i), float(y2_i))]

                if len(pts) >= 2:
                    if stype == "curve" and len(pts) >= 3:
                        surf.draw_curve(pts, halo_argb, width=7.5)
                        surf.draw_curve(pts, col_argb, width=3.0)
                    else:
                        surf.draw_polyline(pts, halo_argb, width=7.5)
                        surf.draw_polyline(pts, col_argb, width=3.0)
                    if shape.get("arrow"):
                        surf.draw_arrow(
                            pts[-2][0],
                            pts[-2][1],
                            pts[-1][0],
                            pts[-1][1],
                            col_argb,
                            width=3.0,
                            halo_argb=halo_argb,
                        )
                    if label:
                        mid_pt = pts[len(pts) // 2]
                        self._draw_badge(
                            surf, mid_pt[0], mid_pt[1] - 20.0, label, color, width, height
                        )

            elif stype == "box":
                if "x2" in shape and "y2" in shape:
                    x2_i, y2_i = self._px(shape["x2"], shape["y2"], width, height)
                    x1, y1 = min(x, float(x2_i)), min(y, float(y2_i))
                    x2, y2 = max(x, float(x2_i)), max(y, float(y2_i))
                else:
                    try:
                        raw_r = float(shape.get("radius", 50.0))
                    except (TypeError, ValueError):
                        raw_r = 50.0
                    half = max(20.0, raw_r * scale_unit)
                    x1, y1 = max(2.0, x - half), max(2.0, y - half)
                    x2, y2 = min(width - 2.0, x + half), min(height - 2.0, y + half)

                surf.fill_rounded_rect(
                    x1,
                    y1,
                    x2,
                    y2,
                    6.0,
                    hex_to_argb(color, 18),
                    stroke_argb=halo_argb,
                    stroke_width=5.0,
                )
                surf.fill_rounded_rect(
                    x1, y1, x2, y2, 6.0, 0, stroke_argb=col_argb, stroke_width=2.0
                )
                c_len = max(8.0, min(26.0, (x2 - x1) / 3.0, (y2 - y1) / 3.0))
                for cx_p, cy_p, dx_s, dy_s in (
                    (x1, y1, 1.0, 1.0),
                    (x2, y1, -1.0, 1.0),
                    (x1, y2, 1.0, -1.0),
                    (x2, y2, -1.0, -1.0),
                ):
                    surf.draw_line(
                        cx_p, cy_p, cx_p + dx_s * c_len, cy_p, col_argb, width=3.8
                    )
                    surf.draw_line(
                        cx_p, cy_p, cx_p, cy_p + dy_s * c_len, col_argb, width=3.8
                    )
                if label:
                    badge_y = y1 - 22.0 if y1 > 44.0 else y2 + 22.0
                    self._draw_badge(
                        surf, (x1 + x2) * 0.5, badge_y, label, color, width, height
                    )

            elif stype == "underline":
                if "x2" in shape:
                    x2_i, _ = self._px(
                        shape["x2"], shape.get("y2", shape.get("y", 500)), width, height
                    )
                    ux1, ux2 = min(x, float(x2_i)), max(x, float(x2_i))
                else:
                    try:
                        raw_r = float(shape.get("radius", 65.0))
                    except (TypeError, ValueError):
                        raw_r = 65.0
                    half = max(28.0, (raw_r / 1000.0) * width)
                    ux1 = max(6.0, x - half)
                    ux2 = min(width - 6.0, x + half)
                surf.draw_line(ux1, y, ux2, y, halo_argb, width=8.0)
                surf.draw_line(ux1, y, ux2, y, col_argb, width=3.5)
                surf.draw_line(ux1, y - 5.0, ux1, y + 3.0, col_argb, width=2.0)
                surf.draw_line(ux2, y - 5.0, ux2, y + 3.0, col_argb, width=2.0)
                if label:
                    badge_y = y + 22.0 if y < height - 48.0 else y - 22.0
                    self._draw_badge(
                        surf, (ux1 + ux2) * 0.5, badge_y, label, color, width, height
                    )

            elif stype == "check":
                r = 18.0
                surf.fill_radial_glow(x, y, r + 8.0, halo_argb, 0)
                surf.fill_ellipse(x, y, r, r, argb(232, 7, 26, 20))
                surf.draw_ellipse(x, y, r, r, col_argb, width=2.4)
                surf.draw_polyline(
                    [(x - 8.0, y + 1.0), (x - 2.0, y + 7.0), (x + 9.0, y - 7.0)],
                    col_argb,
                    width=3.2,
                )
                if label:
                    self._draw_badge(surf, x, y + r + 20.0, label, color, width, height)

            elif stype == "cross":
                r = 18.0
                surf.fill_radial_glow(x, y, r + 8.0, halo_argb, 0)
                surf.fill_ellipse(x, y, r, r, argb(232, 31, 10, 14))
                surf.draw_ellipse(x, y, r, r, col_argb, width=2.4)
                surf.draw_line(x - 7.0, y - 7.0, x + 7.0, y + 7.0, col_argb, width=3.2)
                surf.draw_line(x + 7.0, y - 7.0, x - 7.0, y + 7.0, col_argb, width=3.2)
                if label:
                    self._draw_badge(surf, x, y + r + 20.0, label, color, width, height)

            elif stype == "num":
                raw_n = shape.get("n")
                if raw_n is not None and str(raw_n).strip():
                    num_str = str(raw_n).strip()[:3]
                elif label:
                    num_str = label.split()[0][:3]
                else:
                    num_str = "1"
                r = 19.0
                surf.fill_radial_glow(x, y, r + 8.0, halo_argb, 0)
                surf.fill_ellipse(x, y, r, r, argb(232, 7, 20, 38))
                surf.draw_ellipse(x, y, r, r, col_argb, width=2.4)
                surf.draw_text(
                    num_str,
                    x,
                    y,
                    argb(255, 248, 250, 252),
                    font_family="Consolas",
                    size_pt=12.5,
                    bold=True,
                )
                if label and label != num_str:
                    badge_y = y + r + 20.0 if y < height - 56.0 else y - r - 20.0
                    self._draw_badge(surf, x, badge_y, label, color, width, height)

            elif stype == "text":
                text_str = (
                    label or str(shape.get("text", "") or "").strip() or "J.A.R.V.I.S."
                )
                self._draw_badge(surf, x, y, text_str, color, width, height)

        return first_anchor

    # ------------------------------------------------------------------
    # Structured Diagrams Renderer (`flow`, `mindmap`, `steps`/`card`, `bars`)
    # ------------------------------------------------------------------

    def _compute_panel_bounds(
        self, position: str, kind: str, width: int, height: int
    ) -> Tuple[int, int, int, int]:
        pos = (position or "").strip().lower()
        if pos not in ("right", "left", "center", "top", "bottom"):
            pos = "center" if kind in ("flow", "mindmap") else "right"

        margin = 30
        if pos == "center":
            pw = max(560, min(1320, int(width * 0.70)))
            ph = max(440, min(860, int(height * 0.76)))
            x1 = (width - pw) // 2
            y1 = (height - ph) // 2
        elif pos == "left":
            pw = max(440, min(840, int(width * 0.43)))
            ph = max(420, min(840, int(height * 0.74)))
            x1 = margin
            y1 = (height - ph) // 2
        elif pos == "top":
            pw = max(560, min(1320, int(width * 0.72)))
            ph = max(320, min(520, int(height * 0.44)))
            x1 = (width - pw) // 2
            y1 = margin
        elif pos == "bottom":
            pw = max(560, min(1320, int(width * 0.72)))
            ph = max(320, min(520, int(height * 0.44)))
            x1 = (width - pw) // 2
            y1 = height - ph - margin - 18
        else:  # "right"
            pw = max(440, min(840, int(width * 0.43)))
            ph = max(420, min(840, int(height * 0.74)))
            x1 = width - pw - margin
            y1 = (height - ph) // 2

        x1 = max(12, min(width - 200, x1))
        y1 = max(12, min(height - 200, y1))
        x2 = min(width - 12, x1 + pw)
        y2 = min(height - 12, y1 + ph)
        return (x1, y1, x2, y2)

    def _draw_stark_panel_gdip(
        self,
        surf: Any,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        title: str,
        kind: str,
    ) -> Tuple[int, int, int, int]:
        """Draw the frosted dark-glass Stark HUD panel and return inner content bounds."""
        border_argb = hex_to_argb("#22d3ee", 240)
        halo_argb = hex_to_argb("#22d3ee", 58)

        # Soft outer glow + frosted translucent dark-glass card
        surf.fill_rounded_rect(
            x1 - 3.5, y1 - 3.5, x2 + 3.5, y2 + 3.5, 16.0, 0, stroke_argb=halo_argb, stroke_width=6.0
        )
        surf.fill_rounded_rect(
            x1, y1, x2, y2, 13.0, argb(222, 6, 17, 32), stroke_argb=border_argb, stroke_width=1.8
        )

        header_h = 50
        surf.fill_rounded_rect(
            x1 + 2.0,
            y1 + 2.0,
            x2 - 2.0,
            y1 + header_h,
            11.0,
            argb(225, 11, 31, 56),
            stroke_argb=0,
        )
        surf.draw_line(
            x1 + 6.0, y1 + header_h, x2 - 6.0, y1 + header_h, argb(190, 22, 78, 99), width=1.4
        )

        kind_labels = {
            "flow": "FLUXO",
            "mindmap": "MAPA MENTAL",
            "steps": "PASSOS",
            "card": "RESUMO",
            "bars": "GRÁFICO",
        }
        badge_txt = kind_labels.get(kind, "HUD")
        mw, _ = surf.measure_text(badge_txt, "Consolas", 8.5, True)
        badge_w = max(56.0, mw + 20.0)
        bx1 = float(x1 + 16)
        by1 = float(y1 + 13)
        bx2 = bx1 + badge_w
        by2 = float(y1 + 37)
        surf.fill_rounded_rect(
            bx1,
            by1,
            bx2,
            by2,
            6.0,
            argb(230, 14, 42, 71),
            stroke_argb=hex_to_argb("#ffb020", 230),
            stroke_width=1.4,
        )
        surf.draw_text(
            badge_txt,
            (bx1 + bx2) * 0.5,
            (by1 + by2) * 0.5,
            hex_to_argb("#ffb020", 255),
            font_family="Consolas",
            size_pt=8.5,
            bold=True,
        )

        title_str = str(title or "").strip() or "J.A.R.V.I.S. Diagrama"
        max_title_chars = max(16, int((x2 - bx2 - 56) / 9.5))
        if len(title_str) > max_title_chars:
            title_str = title_str[: max_title_chars - 1].rstrip() + "…"
        surf.draw_text(
            title_str,
            bx2 + 14.0,
            y1 + header_h * 0.5,
            argb(255, 248, 250, 252),
            font_family="Segoe UI",
            size_pt=12.5,
            bold=True,
            align="left",
            valign="center",
        )

        for i in range(3):
            dx = float(x2 - 22 - i * 10)
            col_d = hex_to_argb("#22d3ee", 240) if i == 0 else argb(180, 22, 78, 99)
            surf.draw_line(dx - 5.0, float(y1 + 25), dx, float(y1 + 25), col_d, width=2.4)

        footer_h = 28
        surf.draw_line(
            float(x1 + 14),
            float(y2 - footer_h),
            float(x2 - 14),
            float(y2 - footer_h),
            argb(170, 16, 42, 70),
            width=1.0,
        )
        surf.draw_text(
            "J.A.R.V.I.S. HUD  •  Diga 'apagar' para limpar",
            (x1 + x2) * 0.5,
            y2 - footer_h * 0.5,
            argb(220, 125, 211, 252),
            font_family="Consolas",
            size_pt=8.0,
        )

        clen = 22.0
        for px, py, dx_s, dy_s in (
            (float(x1), float(y1), 1.0, 1.0),
            (float(x2), float(y1), -1.0, 1.0),
            (float(x1), float(y2), 1.0, -1.0),
            (float(x2), float(y2), -1.0, -1.0),
        ):
            surf.draw_line(px, py, px + dx_s * clen, py, border_argb, width=3.8)
            surf.draw_line(px, py, px, py + dy_s * clen, border_argb, width=3.8)

        pad_x = 22
        pad_y = 18
        return (x1 + pad_x, y1 + header_h + pad_y, x2 - pad_x, y2 - footer_h - pad_y)

    def _render_diagram_gdip(
        self, surf: Any, diagram: Dict[str, Any], width: int, height: int
    ) -> None:
        kind = str(diagram.get("kind", "steps")).strip().lower()
        if kind not in ("flow", "mindmap", "steps", "card", "bars"):
            if diagram.get("nodes"):
                kind = "flow"
            elif diagram.get("branches") or diagram.get("center"):
                kind = "mindmap"
            elif diagram.get("bars"):
                kind = "bars"
            else:
                kind = "steps"

        title = str(diagram.get("title", "") or "").strip()
        position = str(diagram.get("position", "") or "").strip().lower()
        x1, y1, x2, y2 = self._compute_panel_bounds(position, kind, width, height)
        cx1, cy1, cx2, cy2 = self._draw_stark_panel_gdip(
            surf, x1, y1, x2, y2, title, kind
        )

        if kind == "flow":
            self._render_flow_diagram_gdip(surf, diagram, cx1, cy1, cx2, cy2)
        elif kind == "mindmap":
            self._render_mindmap_diagram_gdip(surf, diagram, cx1, cy1, cx2, cy2)
        elif kind == "bars":
            self._render_bars_diagram_gdip(surf, diagram, cx1, cy1, cx2, cy2)
        else:
            self._render_steps_diagram_gdip(surf, diagram, cx1, cy1, cx2, cy2)

    def _render_flow_diagram_gdip(
        self,
        surf: Any,
        diagram: Dict[str, Any],
        cx1: int,
        cy1: int,
        cx2: int,
        cy2: int,
    ) -> None:
        raw_nodes = diagram.get("nodes") or []
        raw_edges = diagram.get("edges") or []

        nodes: List[Dict[str, Any]] = []
        node_map: Dict[str, Dict[str, Any]] = {}
        for idx, n in enumerate(raw_nodes):
            if not isinstance(n, dict):
                continue
            nid = str(n.get("id") or f"n{idx}").strip()
            if not nid or nid in node_map:
                continue
            item = {
                "id": nid,
                "label": str(n.get("label") or nid).strip(),
                "shape": str(n.get("shape") or "box").strip().lower(),
                "color": n.get("color"),
            }
            nodes.append(item)
            node_map[nid] = item

        if not nodes:
            return

        edges: List[Dict[str, str]] = []
        adj: Dict[str, List[str]] = {n["id"]: [] for n in nodes}
        in_deg: Dict[str, int] = {n["id"]: 0 for n in nodes}
        for e in raw_edges:
            if not isinstance(e, dict):
                continue
            u = str(e.get("from") or e.get("source") or "").strip()
            v = str(e.get("to") or e.get("target") or "").strip()
            if u in node_map and v in node_map and u != v:
                lbl = str(e.get("label") or "").strip()
                edges.append({"from": u, "to": v, "label": lbl})
                adj[u].append(v)
                in_deg[v] += 1

        layer_of: Dict[str, int] = {}
        roots = [n["id"] for n in nodes if in_deg[n["id"]] == 0] or [nodes[0]["id"]]
        q: deque[str] = deque()
        for r in roots:
            layer_of[r] = 0
            q.append(r)

        max_depth = max(1, len(nodes) - 1)
        relax_budget = len(nodes) * (len(edges) + 2)
        steps = 0
        while q and steps < relax_budget:
            u = q.popleft()
            steps += 1
            for v in adj[u]:
                cand = min(max_depth, layer_of[u] + 1)
                if v not in layer_of or (cand > layer_of[v] and cand <= max_depth):
                    if v in layer_of and u in adj.get(v, []):
                        continue
                    layer_of[v] = cand
                    q.append(v)

        for n in nodes:
            if n["id"] not in layer_of:
                layer_of[n["id"]] = (max(layer_of.values()) + 1) if layer_of else 0

        unique_layers = sorted(set(layer_of.values()))
        remap = {lv: i for i, lv in enumerate(unique_layers)}
        layers: List[List[str]] = [[] for _ in unique_layers]
        for n in nodes:
            lv = remap[layer_of[n["id"]]]
            layer_of[n["id"]] = lv
            layers[lv].append(n["id"])

        area_w = max(120, cx2 - cx1)
        area_h = max(120, cy2 - cy1)
        num_layers = len(layers)
        max_cols = max(len(row) for row in layers)

        row_h = area_h / max(1, num_layers)
        col_w = area_w / max(1, max_cols)
        node_w = max(110.0, min(250.0, col_w * 0.72))
        node_h = max(42.0, min(74.0, row_h * 0.56))
        font_size = 10.0 if (num_layers <= 5 and max_cols <= 3) else 9.0

        pos: Dict[str, Tuple[float, float, float, float]] = {}
        for r_idx, row in enumerate(layers):
            cy = cy1 + (r_idx + 0.5) * row_h
            this_col_w = area_w / max(1, len(row))
            nw = min(node_w, this_col_w * 0.78)
            for c_idx, nid in enumerate(row):
                cx = cx1 + (c_idx + 0.5) * this_col_w
                sk = node_map[nid]["shape"]
                pos[nid] = (
                    cx,
                    cy,
                    nw * (1.06 if sk == "diamond" else 1.0),
                    node_h * (1.22 if sk == "diamond" else 1.0),
                )

        edge_col = hex_to_argb("#38bdf8", 240)
        edge_halo = hex_to_argb("#38bdf8", 85)
        for e in edges:
            u, v, elabel = e["from"], e["to"], e["label"]
            ux, uy, uw, uh = pos[u]
            vx, vy, vw, vh = pos[v]
            lu, lv = layer_of[u], layer_of[v]

            if lv > lu:
                sx, sy = ux, uy + uh / 2.0 + 2.0
                ex, ey = vx, vy - vh / 2.0 - 3.0
                if lv - lu > 1 and abs(ux - vx) < 40.0:
                    bend = (uw * 0.65) if (ux <= (cx1 + cx2) / 2.0) else (-uw * 0.65)
                    mx, my = (sx + ex) / 2.0 + bend, (sy + ey) / 2.0
                    surf.draw_curve([(sx, sy), (mx, my), (ex, ey)], edge_halo, width=5.5)
                    surf.draw_curve([(sx, sy), (mx, my), (ex, ey)], edge_col, width=2.2)
                    surf.draw_arrow(mx, my, ex, ey, edge_col, width=2.2, halo_argb=0)
                    lx, ly = mx, my
                else:
                    surf.draw_arrow(sx, sy, ex, ey, edge_col, width=2.2, halo_argb=edge_halo)
                    lx, ly = (sx + ex) * 0.5, (sy + ey) * 0.5
            elif lv == lu:
                direction = 1.0 if vx >= ux else -1.0
                sx, sy = ux + direction * (uw / 2.0 + 2.0), uy
                ex, ey = vx - direction * (vw / 2.0 + 3.0), vy
                surf.draw_arrow(sx, sy, ex, ey, edge_col, width=2.2, halo_argb=edge_halo)
                lx, ly = (sx + ex) * 0.5, (sy + ey) * 0.5 - 14.0
            else:
                sx, sy = ux + uw / 2.0 + 2.0, uy
                ex, ey = vx + vw / 2.0 + 3.0, vy
                loop_x = min(float(cx2 - 8), max(sx, ex) + 38.0)
                pts = [(sx, sy), (loop_x, sy), (loop_x, ey), (ex, ey)]
                surf.draw_curve(pts, edge_halo, width=5.5)
                surf.draw_curve(pts, edge_col, width=2.2)
                surf.draw_arrow(loop_x, ey, ex, ey, edge_col, width=2.2, halo_argb=0)
                lx, ly = loop_x - 4.0, (sy + ey) * 0.5

            if elabel:
                elbl = elabel[:18]
                ew = max(36.0, len(elbl) * 7.2 + 14.0)
                eh = 20.0
                surf.fill_rounded_rect(
                    lx - ew * 0.5,
                    ly - eh * 0.5,
                    lx + ew * 0.5,
                    ly + eh * 0.5,
                    7.0,
                    argb(235, 7, 20, 38),
                    stroke_argb=hex_to_argb("#ffb020", 220),
                    stroke_width=1.2,
                )
                surf.draw_text(
                    elbl, lx, ly, hex_to_argb("#fde68a", 255), font_family="Consolas", size_pt=8.0, bold=True
                )

        for n in nodes:
            cx, cy, nw, nh = pos[n["id"]]
            skind = n["shape"]
            default_col = (
                "#ffb020"
                if skind == "diamond"
                else ("#34d399" if skind == "round" else "#22d3ee")
            )
            col = _safe_color(n.get("color"), default_col)
            col_argb = hex_to_argb(col, 245)
            halo_argb = hex_to_argb(col, 72)
            fill_argb = argb(230, 27, 22, 10) if skind == "diamond" else argb(228, 11, 31, 56)

            x1, y1 = cx - nw * 0.5, cy - nh * 0.5
            x2, y2 = cx + nw * 0.5, cy + nh * 0.5
            if skind == "diamond":
                dpts = [(cx, y1), (x2, cy), (cx, y2), (x1, cy)]
                dpts_h = [(cx, y1 - 2.0), (x2 + 2.0, cy), (cx, y2 + 2.0), (x1 - 2.0, cy)]
                surf.fill_polygon(dpts_h, 0, stroke_argb=halo_argb, stroke_width=4.0)
                surf.fill_polygon(dpts, fill_argb, stroke_argb=col_argb, stroke_width=2.2)
                wrap_chars = max(8, int((nw * 0.62) / (font_size * 0.68)))
            elif skind == "round":
                rad = nh * 0.5
                surf.fill_rounded_rect(x1 - 2.0, y1 - 2.0, x2 + 2.0, y2 + 2.0, rad, 0, stroke_argb=halo_argb, stroke_width=4.0)
                surf.fill_rounded_rect(x1, y1, x2, y2, rad, fill_argb, stroke_argb=col_argb, stroke_width=2.2)
                wrap_chars = max(10, int((nw - 22.0) / (font_size * 0.68)))
            else:
                surf.fill_rounded_rect(x1 - 2.0, y1 - 2.0, x2 + 2.0, y2 + 2.0, 10.0, 0, stroke_argb=halo_argb, stroke_width=4.0)
                surf.fill_rounded_rect(x1, y1, x2, y2, 9.0, fill_argb, stroke_argb=col_argb, stroke_width=2.0)
                surf.draw_line(x1 + 3.5, y1 + 9.0, x1 + 3.5, y2 - 9.0, col_argb, width=3.0)
                wrap_chars = max(10, int((nw - 20.0) / (font_size * 0.68)))

            wrapped = _wrap_text_lines(n["label"], wrap_chars, max_lines=3)
            surf.draw_text(
                wrapped,
                cx,
                cy,
                argb(255, 248, 250, 252),
                font_family="Segoe UI",
                size_pt=font_size,
                bold=True,
                max_width=nw - 12.0,
                max_height=nh - 6.0,
            )

    def _render_mindmap_diagram_gdip(
        self,
        surf: Any,
        diagram: Dict[str, Any],
        cx1: int,
        cy1: int,
        cx2: int,
        cy2: int,
    ) -> None:
        center_text = str(
            diagram.get("center") or diagram.get("title") or "Tópico Central"
        ).strip()
        raw_branches = diagram.get("branches") or []
        branches: List[Dict[str, Any]] = []
        for idx, b in enumerate(raw_branches):
            if isinstance(b, str):
                branches.append(
                    {"label": b.strip(), "items": [], "color": _MINDMAP_PALETTE[idx % len(_MINDMAP_PALETTE)]}
                )
            elif isinstance(b, dict):
                lbl = str(b.get("label") or b.get("title") or f"Ramo {idx + 1}").strip()
                items = [
                    str(it).strip() for it in (b.get("items") or []) if str(it or "").strip()
                ][:5]
                col = _safe_color(b.get("color"), _MINDMAP_PALETTE[idx % len(_MINDMAP_PALETTE)])
                branches.append({"label": lbl, "items": items, "color": col})

        area_w = max(200, cx2 - cx1)
        area_h = max(160, cy2 - cy1)
        mid_x = (cx1 + cx2) * 0.5
        mid_y = (cy1 + cy2) * 0.5
        has_any_items = any(bool(b["items"]) for b in branches)
        center_w = max(120.0, min(200.0, area_w * 0.22))
        center_h = max(56.0, min(82.0, area_h * 0.16))

        right_branches = [b for idx, b in enumerate(branches) if idx % 2 == 0]
        left_branches = [b for idx, b in enumerate(branches) if idx % 2 == 1]

        def _render_side(side_branches: List[Dict[str, Any]], direction: float) -> None:
            if not side_branches:
                return
            n_b = len(side_branches)
            slot_h = area_h / max(1, n_b)
            branch_w = max(108.0, min(176.0, area_w * (0.19 if has_any_items else 0.26)))
            branch_h = max(34.0, min(48.0, slot_h * 0.42))
            bx = mid_x + direction * (
                center_w * 0.5 + (area_w * 0.14 if has_any_items else area_w * 0.20)
            )
            sub_x_center = (
                (bx + direction * (branch_w * 0.5) + (cx2 if direction > 0 else cx1)) * 0.5
            )
            sub_w = max(
                92.0,
                abs((cx2 if direction > 0 else cx1) - (bx + direction * (branch_w * 0.5 + 18.0))) - 10.0,
            )

            for idx, b in enumerate(side_branches):
                by = cy1 + (idx + 0.5) * slot_h
                col = b["color"]
                col_argb = hex_to_argb(col, 240)
                halo_argb = hex_to_argb(col, 80)

                sx = mid_x + direction * (center_w * 0.5)
                ex = bx - direction * (branch_w * 0.5)
                ctrl_x = (sx + ex) * 0.5
                curve_pts = [(sx, mid_y), (ctrl_x, mid_y), (ctrl_x, by), (ex, by)]
                surf.draw_curve(curve_pts, halo_argb, width=5.5)
                surf.draw_curve(curve_pts, col_argb, width=2.4)

                items = b["items"]
                if items:
                    sub_span = min(slot_h * 0.88, len(items) * 32.0)
                    sub_step = sub_span / max(1, len(items))
                    sub_top = by - sub_span * 0.5
                    sub_h = max(22.0, min(28.0, sub_step - 5.0))
                    for j, it_txt in enumerate(items):
                        iy = sub_top + (j + 0.5) * sub_step
                        bsx = bx + direction * (branch_w * 0.5)
                        bex = sub_x_center - direction * (sub_w * 0.5)
                        bctrl = (bsx + bex) * 0.5
                        surf.draw_curve(
                            [(bsx, by), (bctrl, by), (bctrl, iy), (bex, iy)],
                            hex_to_argb(col, 200),
                            width=1.5,
                        )
                        surf.fill_rounded_rect(
                            sub_x_center - sub_w * 0.5,
                            iy - sub_h * 0.5,
                            sub_x_center + sub_w * 0.5,
                            iy + sub_h * 0.5,
                            7.0,
                            argb(222, 9, 25, 46),
                            stroke_argb=hex_to_argb(col, 175),
                            stroke_width=1.2,
                        )
                        max_sc = max(10, int((sub_w - 14.0) / 6.2))
                        surf.draw_text(
                            _wrap_text_lines(it_txt, max_sc, max_lines=1),
                            sub_x_center,
                            iy,
                            argb(255, 226, 232, 240),
                            font_family="Segoe UI",
                            size_pt=8.0,
                            max_width=sub_w - 8.0,
                        )

                surf.fill_rounded_rect(
                    bx - branch_w * 0.5 - 2.0,
                    by - branch_h * 0.5 - 2.0,
                    bx + branch_w * 0.5 + 2.0,
                    by + branch_h * 0.5 + 2.0,
                    12.0,
                    0,
                    stroke_argb=halo_argb,
                    stroke_width=3.5,
                )
                surf.fill_rounded_rect(
                    bx - branch_w * 0.5,
                    by - branch_h * 0.5,
                    bx + branch_w * 0.5,
                    by + branch_h * 0.5,
                    11.0,
                    argb(232, 11, 31, 56),
                    stroke_argb=col_argb,
                    stroke_width=2.0,
                )
                max_bc = max(10, int((branch_w - 16.0) / 6.8))
                surf.draw_text(
                    _wrap_text_lines(b["label"], max_bc, max_lines=2),
                    bx,
                    by,
                    argb(255, 248, 250, 252),
                    font_family="Segoe UI",
                    size_pt=9.0,
                    bold=True,
                    max_width=branch_w - 10.0,
                    max_height=branch_h - 4.0,
                )

        _render_side(right_branches, 1.0)
        _render_side(left_branches, -1.0)

        surf.fill_rounded_rect(
            mid_x - center_w * 0.5 - 4.0,
            mid_y - center_h * 0.5 - 4.0,
            mid_x + center_w * 0.5 + 4.0,
            mid_y + center_h * 0.5 + 4.0,
            center_h * 0.5,
            0,
            stroke_argb=hex_to_argb("#22d3ee", 70),
            stroke_width=5.0,
        )
        surf.fill_rounded_rect(
            mid_x - center_w * 0.5,
            mid_y - center_h * 0.5,
            mid_x + center_w * 0.5,
            mid_y + center_h * 0.5,
            center_h * 0.5,
            argb(238, 14, 42, 71),
            stroke_argb=hex_to_argb("#22d3ee", 245),
            stroke_width=2.4,
        )
        max_cc = max(10, int((center_w - 22.0) / 7.8))
        surf.draw_text(
            _wrap_text_lines(center_text, max_cc, max_lines=3),
            mid_x,
            mid_y,
            argb(255, 248, 250, 252),
            font_family="Segoe UI",
            size_pt=10.5,
            bold=True,
            max_width=center_w - 14.0,
            max_height=center_h - 6.0,
        )

    def _render_steps_diagram_gdip(
        self,
        surf: Any,
        diagram: Dict[str, Any],
        cx1: int,
        cy1: int,
        cx2: int,
        cy2: int,
    ) -> None:
        raw_items = diagram.get("items") or diagram.get("steps") or []
        items: List[Tuple[str, str]] = []
        for it in raw_items:
            if isinstance(it, dict):
                t = str(it.get("title") or it.get("label") or "").strip()
                d = str(it.get("detail") or it.get("description") or it.get("text") or "").strip()
                if t or d:
                    items.append((t or d, d if t else ""))
            elif str(it or "").strip():
                items.append((str(it).strip(), ""))

        if not items:
            return
        items = items[:10]

        n = len(items)
        area_h = max(140, cy2 - cy1)
        gap = 10.0 if n <= 6 else 7.0
        card_h = max(36.0, min(88.0, (area_h - gap * (n - 1)) / n))
        total_h = n * card_h + (n - 1) * gap
        start_y = cy1 + max(0.0, (area_h - total_h) * 0.5)

        badge_cx = float(cx1 + 22)
        card_x1 = float(cx1 + 52)
        card_x2 = float(cx2 - 4)

        if n > 1:
            first_y = start_y + card_h * 0.5
            last_y = start_y + (n - 1) * (card_h + gap) + card_h * 0.5
            surf.draw_line(badge_cx, first_y, badge_cx, last_y, argb(200, 22, 78, 99), width=3.0)

        font_sz = 10.0 if n <= 6 else 9.0
        max_chars = max(18, int((card_x2 - card_x1 - 28.0) / (font_sz * 0.68)))

        for idx, (title_txt, detail_txt) in enumerate(items):
            y1 = start_y + idx * (card_h + gap)
            y2 = y1 + card_h
            ym = (y1 + y2) * 0.5
            accent = "#22d3ee" if (idx % 2 == 0) else "#38bdf8"
            acc_argb = hex_to_argb(accent, 245)

            br = 16.0 if card_h >= 44.0 else 13.0
            surf.fill_radial_glow(badge_cx, ym, br + 6.0, hex_to_argb(accent, 80), 0)
            surf.fill_ellipse(badge_cx, ym, br, br, argb(235, 7, 20, 38))
            surf.draw_ellipse(badge_cx, ym, br, br, acc_argb, width=2.0)
            surf.draw_text(
                str(idx + 1),
                badge_cx,
                ym,
                argb(255, 248, 250, 252),
                font_family="Consolas",
                size_pt=10.5 if br >= 16.0 else 9.0,
                bold=True,
            )

            surf.fill_rounded_rect(
                card_x1,
                y1,
                card_x2,
                y2,
                9.0,
                argb(220, 11, 31, 56),
                stroke_argb=argb(190, 22, 78, 99),
                stroke_width=1.4,
            )
            surf.draw_line(card_x1 + 3.5, y1 + 7.0, card_x1 + 3.5, y2 - 7.0, acc_argb, width=3.2)

            text_w = max(80.0, card_x2 - card_x1 - 24.0)
            if detail_txt:
                surf.draw_text(
                    _wrap_text_lines(title_txt, max_chars, max_lines=1),
                    card_x1 + 16.0,
                    y1 + card_h * 0.32,
                    argb(255, 248, 250, 252),
                    font_family="Segoe UI",
                    size_pt=font_sz,
                    bold=True,
                    align="left",
                    valign="center",
                    max_width=text_w,
                )
                surf.draw_text(
                    _wrap_text_lines(detail_txt, max_chars + 6, max_lines=2),
                    card_x1 + 16.0,
                    y1 + card_h * 0.68,
                    argb(255, 203, 213, 225),
                    font_family="Segoe UI",
                    size_pt=max(8.0, font_sz - 1.0),
                    bold=False,
                    align="left",
                    valign="center",
                    max_width=text_w,
                )
            else:
                surf.draw_text(
                    _wrap_text_lines(title_txt, max_chars, max_lines=2),
                    card_x1 + 16.0,
                    ym,
                    argb(255, 241, 245, 249),
                    font_family="Segoe UI",
                    size_pt=font_sz,
                    bold=True,
                    align="left",
                    valign="center",
                    max_width=text_w,
                    max_height=card_h - 6.0,
                )

    def _render_bars_diagram_gdip(
        self,
        surf: Any,
        diagram: Dict[str, Any],
        cx1: int,
        cy1: int,
        cx2: int,
        cy2: int,
    ) -> None:
        raw_bars = diagram.get("bars") or diagram.get("items") or []
        bars: List[Dict[str, Any]] = []
        for idx, b in enumerate(raw_bars):
            if not isinstance(b, dict):
                continue
            lbl = str(b.get("label") or f"Item {idx + 1}").strip()
            try:
                val = float(b.get("value", 0))
            except (TypeError, ValueError):
                val = 0.0
            col = _safe_color(b.get("color"), _MINDMAP_PALETTE[idx % len(_MINDMAP_PALETTE)])
            bars.append({"label": lbl, "value": val, "color": col})

        if not bars:
            return
        bars = bars[:12]

        max_val = max((abs(b["value"]) for b in bars), default=1.0)
        if max_val <= 0.0:
            max_val = 1.0

        area_w = max(180, cx2 - cx1)
        area_h = max(140, cy2 - cy1)
        label_w = max(90.0, min(200.0, area_w * 0.28))
        val_w = 64.0
        bar_x1 = cx1 + label_w + 10.0
        bar_x2 = cx2 - val_w
        bar_span = max(60.0, bar_x2 - bar_x1)

        for frac in (0.25, 0.5, 0.75, 1.0):
            gx = bar_x1 + bar_span * frac
            surf.draw_line(gx, float(cy1), gx, float(cy2), argb(145, 16, 42, 70), width=1.0, dash=True)

        n = len(bars)
        gap = 12.0 if n <= 6 else 8.0
        row_h = max(24.0, min(58.0, (area_h - gap * (n - 1)) / n))
        total_h = n * row_h + (n - 1) * gap
        start_y = cy1 + max(0.0, (area_h - total_h) * 0.5)
        max_lbl_chars = max(10, int((label_w - 8.0) / 6.8))

        for idx, b in enumerate(bars):
            y1 = start_y + idx * (row_h + gap)
            y2 = y1 + row_h
            ym = (y1 + y2) * 0.5
            col = b["color"]
            col_argb = hex_to_argb(col, 240)
            halo_argb = hex_to_argb(col, 72)
            frac = max(0.0, min(1.0, abs(b["value"]) / max_val))
            bw = max(6.0, bar_span * frac)

            surf.draw_text(
                _wrap_text_lines(b["label"], max_lbl_chars, max_lines=2),
                cx1 + label_w,
                ym,
                argb(255, 226, 232, 240),
                font_family="Segoe UI",
                size_pt=10.0 if n <= 7 else 9.0,
                bold=True,
                align="right",
                valign="center",
                max_width=label_w - 4.0,
            )

            bar_h = max(16.0, min(32.0, row_h * 0.68))
            by1 = ym - bar_h * 0.5
            by2 = ym + bar_h * 0.5
            surf.fill_rounded_rect(
                bar_x1,
                by1,
                bar_x2,
                by2,
                6.0,
                argb(200, 11, 31, 56),
                stroke_argb=argb(180, 19, 51, 82),
                stroke_width=1.0,
            )
            surf.fill_rounded_rect(
                bar_x1, by1 - 1.5, bar_x1 + bw, by2 + 1.5, 6.0, halo_argb
            )
            surf.fill_rounded_rect(bar_x1, by1, bar_x1 + bw, by2, 6.0, col_argb)
            if bw > 14.0:
                surf.draw_line(
                    bar_x1 + 5.0, by1 + 2.5, bar_x1 + bw - 5.0, by1 + 2.5, argb(200, 248, 250, 252), width=1.4
                )

            val = b["value"]
            val_str = f"{int(val)}" if abs(val - round(val)) < 1e-6 else f"{val:.1f}"
            surf.draw_text(
                val_str,
                bar_x2 + 10.0,
                ym,
                col_argb,
                font_family="Consolas",
                size_pt=10.0,
                bold=True,
                align="left",
                valign="center",
            )


# ---------------------------------------------------------------------------
# Main Tk Coordinator (`StarkOverlayApp`)
# ---------------------------------------------------------------------------


class StarkOverlayApp:
    """Hosts both `BuddyWindow` (always alive) and `MarksOverlay` (on-demand)."""

    def __init__(
        self,
        cmd_queue: "queue.Queue[Dict[str, Any]]",
        stop_event: threading.Event,
        native_bridge: Optional[NativeLiveVoiceBridge] = None,
    ) -> None:
        import tkinter as tk

        self._tk = tk
        self._queue = cmd_queue
        self._stop_event = stop_event
        self._native_bridge = native_bridge
        self._last_native_idle_at: float = 0.0
        self._sse_listening_deadline: float = 0.0

        # Hidden master root so Win32 Layered windows receive message pumping at 60 FPS
        self.root = tk.Tk()
        self.root.title("OpenJarvis HUD Master")
        self.root.overrideredirect(True)
        self.root.geometry("1x1+0+0")
        self.root.withdraw()

        self.buddy = BuddyWindow(self.root, tk)
        self.marks = MarksOverlay(self.root, tk)

        self.root.after(BUDDY_FPS_MS, self._tick)

    def clear(self) -> None:
        """Clear ONLY drawings/diagrams — never hides the floating Buddy Orb."""
        self.marks.clear()

    def destroy(self) -> None:
        try:
            self.buddy.destroy()
        except Exception:
            pass
        try:
            self.marks.destroy()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    def handle_event(self, event: Dict[str, Any]) -> None:
        if not isinstance(event, dict):
            return
        action = str(event.get("action", "")).strip().lower()
        if action == "clear":
            self.marks.clear()
        elif action == "ink":
            self.marks.set_ink_trail(
                event.get("points") or [],
                closed=bool(event.get("closed", False)),
                monitor=event.get("monitor"),
            )
        elif action == "ink_fade":
            try:
                dur = float(event.get("duration", 1.1) or 1.1)
            except (TypeError, ValueError):
                dur = 1.1
            self.marks.fade_ink_trail(duration=dur)
        elif action == "buddy_state":
            st = str(event.get("state", "idle")).strip().lower()
            source = str(event.get("_source", "")).strip().lower()
            if source == "native":
                self._sse_listening_deadline = 0.0
                if st == "idle":
                    self._last_native_idle_at = time.monotonic()
                self.buddy.set_state(st)
            else:
                if (
                    source == "sse"
                    and self._native_bridge is not None
                    and self._native_bridge.is_open_call()
                    and st in ("listening", "idle")
                ):
                    st = "open_call"
                    self._sse_listening_deadline = 0.0
                elif source == "sse" and st == "listening":
                    if (
                        self._native_bridge is not None
                        and not self._native_bridge.is_mic_active()
                        and (
                            self._native_bridge.is_ws_active()
                            or (time.monotonic() - self._last_native_idle_at) < 4.0
                        )
                    ):
                        st = "idle"
                        self._sse_listening_deadline = 0.0
                    else:
                        self._sse_listening_deadline = time.monotonic() + 25.0
                else:
                    self._sse_listening_deadline = 0.0
                self.buddy.set_state(st)
        elif action == "buddy_caption":
            source = str(event.get("_source", "")).strip().lower()
            if (
                source == "sse"
                and self._native_bridge is not None
                and self._native_bridge.is_ws_active()
            ):
                return
            self.buddy.set_caption(
                str(event.get("text", "")),
                done=bool(event.get("done", False)),
            )
        elif action == "live_control":
            bridge = self._native_bridge
            if bridge is None:
                return
            ctrl = str(event.get("control") or "").strip().lower()

            def _run_control() -> None:
                try:
                    if ctrl == "ptt_down":
                        bridge.on_talk_down(
                            capture_vision=bool(event.get("vision", True))
                        )
                    elif ctrl == "ptt_up":
                        bridge.on_talk_up()
                    elif ctrl == "toggle_open_call":
                        bridge.toggle_open_call()
                    elif ctrl == "start_open_call":
                        bridge.start_open_call()
                    elif ctrl == "stop_open_call":
                        bridge.stop_open_call()
                    elif ctrl == "hands_free_action":
                        bridge.hands_free_action()
                    elif ctrl == "send_text":
                        bridge.send_text(str(event.get("text") or ""))
                    elif ctrl == "capture_screen":
                        bridge.capture_screen(
                            str(event.get("monitor") or "cursor")
                        )
                    elif ctrl == "set_mute_output":
                        bridge.set_output_muted(bool(event.get("muted", False)))
                    elif ctrl == "flush":
                        bridge.flush_playback()
                except Exception:
                    pass

            threading.Thread(
                target=_run_control,
                name="jarvis-hud-live-ctrl",
                daemon=True,
            ).start()
        elif action == "buddy_toggle":
            vis = event.get("visible")
            self.buddy.set_visible(None if vis is None else bool(vis))
        elif action in ("draw", "diagram", "click_pulse"):
            anchor = self.marks.render_event(event)
            if action == "diagram":
                self.buddy.nudge_toward(None, None, duration=1.0)
            elif anchor is not None:
                self.buddy.nudge_toward(anchor[0], anchor[1], duration=0.95)
            else:
                self.buddy.nudge_toward(None, None, duration=0.8)

    def _tick(self) -> None:
        if self._stop_event.is_set():
            try:
                self.root.quit()
            except Exception:
                pass
            return

        # Drain overlay command queue
        for _ in range(32):
            try:
                event = self._queue.get_nowait()
            except queue.Empty:
                break
            try:
                self.handle_event(event)
            except Exception:
                pass

        # Safety guard: never leave an SSE-driven "listening" orb stuck forever
        if (
            self._sse_listening_deadline > 0.0
            and self.buddy.state == "listening"
            and time.monotonic() >= self._sse_listening_deadline
            and (
                self._native_bridge is None
                or not self._native_bridge.is_mic_active()
            )
        ):
            self._sse_listening_deadline = 0.0
            self.buddy.set_state("idle")

        # 60 FPS Buddy spring physics + per-pixel alpha orb + overlay animations
        try:
            self.buddy.tick()
        except Exception:
            pass
        try:
            self.marks.tick_animations()
        except Exception:
            pass

        self.root.after(BUDDY_FPS_MS, self._tick)

    def run(self) -> None:
        self.root.mainloop()


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(description="OpenJarvis Windows Desktop Helper")
    parser.add_argument(
        "--api-url",
        default=DEFAULT_API_URL,
        help=f"OpenJarvis API base URL (default: {DEFAULT_API_URL})",
    )
    parser.add_argument(
        "--test-only",
        action="store_true",
        help="Verify imports, DPI awareness, and monitor detection without launching GUI.",
    )
    parser.add_argument(
        "--replace",
        action="store_true",
        help="Terminate any stale jarvis_desktop_helper.py processes before starting.",
    )
    args = parser.parse_args()

    enable_dpi_awareness()

    if args.test_only:
        import tkinter  # noqa: F401 — verify tkinter is available

        monitors = get_monitors()
        cx, cy = get_cursor_pos()
        print(
            json.dumps(
                {
                    "ok": True,
                    "api_url": args.api_url,
                    "monitors": monitors,
                    "cursor": [cx, cy],
                    "tkinter": True,
                    "gdiplus_layered": bool(_GDIPLUS_AVAILABLE),
                    "ink_circle_ready": InkCircleDetector is not None,
                    "open_call_ready": True,
                    "spotlight_ready": True,
                    "wda_exclude_from_capture": hasattr(
                        _user32, "SetWindowDisplayAffinity"
                    ),
                    "buddy_ready": True,
                    "native_audio_ready": is_native_audio_available(),
                    "diagram_kinds": ["flow", "mindmap", "steps", "bars"],
                },
                ensure_ascii=False,
            )
        )
        return 0

    if args.replace:
        _terminate_existing_helpers(timeout=1.8)

    mutex_handle = acquire_single_instance_mutex()
    if mutex_handle is None and args.replace:
        # Briefly wait for Windows kernel to release mutex from just-terminated helper
        for _ in range(10):
            time.sleep(0.1)
            mutex_handle = acquire_single_instance_mutex()
            if mutex_handle is not None:
                break
    if mutex_handle is None:
        return 0

    stop_event = threading.Event()
    cmd_queue: "queue.Queue[Dict[str, Any]]" = queue.Queue(maxsize=96)

    native_bridge: Optional[NativeLiveVoiceBridge] = None
    if is_native_audio_available():
        try:
            native_bridge = NativeLiveVoiceBridge(
                args.api_url,
                cmd_queue=cmd_queue,
                stop_event=stop_event,
            )
        except Exception:
            native_bridge = None

    sse_thread = threading.Thread(
        target=_sse_overlay_listener,
        args=(args.api_url, cmd_queue, stop_event, native_bridge is not None),
        name="jarvis-overlay-sse",
        daemon=True,
    )
    hotkey_thread = threading.Thread(
        target=_hotkey_poller,
        args=(args.api_url, stop_event, native_bridge, cmd_queue),
        name="jarvis-global-hotkeys",
        daemon=True,
    )
    sse_thread.start()
    hotkey_thread.start()

    app: Optional[StarkOverlayApp] = None
    try:
        app = StarkOverlayApp(cmd_queue, stop_event, native_bridge=native_bridge)
        app.run()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        if app is not None:
            app.destroy()
        if native_bridge is not None:
            try:
                native_bridge.close()
            except Exception:
                pass
        _kernel32.CloseHandle(mutex_handle)
    return 0


if __name__ == "__main__":
    sys.exit(main())
