"""Windows desktop control tool for OpenJarvis.

Allows the agent to:
- Open any installed Windows application (common aliases + Start Menu shortcut search)
- Search and directly play a YouTube video
- Open or search music on Spotify
- Control Windows media playback and volume
- Open websites in the default browser
- Type text (with full Portuguese Unicode support) into any focused or target window
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import glob
import json
import os
import re
import shutil
import subprocess
import time
import urllib.parse
import urllib.request
import uuid
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

VK_BACK = 0x08
VK_TAB = 0x09
VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_ESCAPE = 0x1B
VK_SPACE = 0x20
VK_PRIOR = 0x21
VK_NEXT = 0x22
VK_END = 0x23
VK_HOME = 0x24
VK_LEFT = 0x25
VK_UP = 0x26
VK_RIGHT = 0x27
VK_DOWN = 0x28
VK_INSERT = 0x2D
VK_DELETE = 0x2E
VK_A = 0x41
VK_K = 0x4B
VK_V = 0x56
VK_Z = 0x5A
VK_LWIN = 0x5B
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
MOUSEEVENTF_WHEEL = 0x0800
WHEEL_DELTA = 120

_EXTENDED_VKS = {
    VK_PRIOR,
    VK_NEXT,
    VK_END,
    VK_HOME,
    VK_LEFT,
    VK_UP,
    VK_RIGHT,
    VK_DOWN,
    VK_INSERT,
    VK_DELETE,
    VK_LWIN,
}

_MODIFIER_VK_MAP: Dict[str, int] = {
    "ctrl": VK_CONTROL,
    "control": VK_CONTROL,
    "shift": VK_SHIFT,
    "alt": VK_MENU,
    "menu": VK_MENU,
    "win": VK_LWIN,
    "windows": VK_LWIN,
    "meta": VK_LWIN,
    "super": VK_LWIN,
}

_NAMED_VK_MAP: Dict[str, int] = {
    "enter": VK_RETURN,
    "return": VK_RETURN,
    "esc": VK_ESCAPE,
    "escape": VK_ESCAPE,
    "tab": VK_TAB,
    "backspace": VK_BACK,
    "back": VK_BACK,
    "bs": VK_BACK,
    "delete": VK_DELETE,
    "del": VK_DELETE,
    "insert": VK_INSERT,
    "ins": VK_INSERT,
    "space": VK_SPACE,
    "espaco": VK_SPACE,
    "espaço": VK_SPACE,
    "up": VK_UP,
    "cima": VK_UP,
    "down": VK_DOWN,
    "baixo": VK_DOWN,
    "left": VK_LEFT,
    "esquerda": VK_LEFT,
    "right": VK_RIGHT,
    "direita": VK_RIGHT,
    "home": VK_HOME,
    "end": VK_END,
    "pageup": VK_PRIOR,
    "pgup": VK_PRIOR,
    "page_up": VK_PRIOR,
    "pagedown": VK_NEXT,
    "pgdn": VK_NEXT,
    "page_down": VK_NEXT,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
}

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
SW_SHOWNORMAL = 1
SW_MAXIMIZE = 3
SW_MINIMIZE = 6
SW_RESTORE = 9
WM_CLOSE = 0x0010
MONITOR_DEFAULTTONEAREST = 2
SWP_NOZORDER = 0x0004
SWP_SHOWWINDOW = 0x0040

_BROWSER_PROCS = ("chrome.exe", "msedge.exe", "brave.exe", "firefox.exe", "opera.exe")
_BROWSER_TITLE_HINTS = ("chrome", "edge", "brave", "firefox", "opera")


class _WIN_RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _WIN_MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", _WIN_RECT),
        ("rcWork", _WIN_RECT),
        ("dwFlags", wintypes.DWORD),
    ]

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
_kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
_kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalLock.restype = ctypes.c_void_p
_kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalUnlock.restype = wintypes.BOOL
_kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
_kernel32.GlobalFree.restype = wintypes.HGLOBAL
_kernel32.GetCurrentThreadId.argtypes = []
_kernel32.GetCurrentThreadId.restype = wintypes.DWORD

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.OpenClipboard.argtypes = [wintypes.HWND]
_user32.OpenClipboard.restype = wintypes.BOOL
_user32.CloseClipboard.argtypes = []
_user32.CloseClipboard.restype = wintypes.BOOL
_user32.EmptyClipboard.argtypes = []
_user32.EmptyClipboard.restype = wintypes.BOOL
_user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
_user32.SetClipboardData.restype = wintypes.HANDLE
_user32.GetClipboardData.argtypes = [wintypes.UINT]
_user32.GetClipboardData.restype = wintypes.HANDLE
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.IsWindowVisible.restype = wintypes.BOOL
_user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_user32.GetWindowTextLengthW.restype = ctypes.c_int
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowTextW.restype = ctypes.c_int
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD
_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.IsIconic.restype = wintypes.BOOL
_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.ShowWindow.restype = wintypes.BOOL
_user32.GetForegroundWindow.argtypes = []
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
_user32.AttachThreadInput.restype = wintypes.BOOL
_user32.SetForegroundWindow.argtypes = [wintypes.HWND]
_user32.SetForegroundWindow.restype = wintypes.BOOL
_user32.BringWindowToTop.argtypes = [wintypes.HWND]
_user32.BringWindowToTop.restype = wintypes.BOOL
_user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.PostMessageW.restype = wintypes.BOOL
_user32.SetWindowPos.argtypes = [
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
_user32.SetWindowPos.restype = wintypes.BOOL
_user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
_user32.MonitorFromWindow.restype = wintypes.HMONITOR
_user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_WIN_MONITORINFO)]
_user32.GetMonitorInfoW.restype = wintypes.BOOL
_user32.IsWindow.argtypes = [wintypes.HWND]
_user32.IsWindow.restype = wintypes.BOOL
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

_ole32 = ctypes.WinDLL("ole32", use_last_error=True)
_ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
_ole32.CoTaskMemFree.restype = None


class _WIN_GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


_shell32 = ctypes.WinDLL("shell32", use_last_error=True)
_shell32.SHGetKnownFolderPath.argtypes = [
    ctypes.POINTER(_WIN_GUID),
    wintypes.DWORD,
    wintypes.HANDLE,
    ctypes.POINTER(ctypes.c_void_p),
]
_shell32.SHGetKnownFolderPath.restype = ctypes.c_long

_FOLDERID_DOWNLOADS_STR = "{374DE290-123F-4565-9164-39C4925E467B}"

_APP_PROCESS_HINTS: Dict[str, List[str]] = {
    "antigravity": ["antigravity.exe"],
    "vscode": ["code.exe"],
    "vs code": ["code.exe"],
    "code": ["code.exe"],
    "obsidian": ["obsidian.exe"],
    "spotify": ["spotify.exe"],
    "whatsapp": ["whatsapp.exe", "whatsapp.root.exe"],
    "discord": ["discord.exe"],
    "chrome": ["chrome.exe"],
    "google": ["chrome.exe"],
    "edge": ["msedge.exe"],
    "firefox": ["firefox.exe"],
    "brave": ["brave.exe"],
    "opera": ["opera.exe"],
    "bloco de notas": ["notepad.exe"],
    "notepad": ["notepad.exe"],
    "calculadora": ["calculatorapp.exe", "calc.exe", "applicationframehost.exe"],
    "calculator": ["calculatorapp.exe", "calc.exe", "applicationframehost.exe"],
    "explorador": ["explorer.exe"],
    "arquivos": ["explorer.exe"],
    "terminal": ["windowsterminal.exe", "powershell.exe", "pwsh.exe", "cmd.exe"],
    "powershell": ["windowsterminal.exe", "powershell.exe", "pwsh.exe"],
    "cmd": ["windowsterminal.exe", "cmd.exe"],
    "word": ["winword.exe"],
    "excel": ["excel.exe"],
}


def _get_known_folder_path(guid_str: str, fallback: Path) -> Path:
    """Resolve real Windows Known Folder (even if localized/OneDrive-redirected)."""
    try:
        uid = uuid.UUID(guid_str)
        raw = uid.bytes_le
        g = _WIN_GUID.from_buffer_copy(raw)
        out_ptr = ctypes.c_void_p()
        hr = _shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(out_ptr))
        if hr == 0 and out_ptr.value:
            try:
                resolved = ctypes.wstring_at(out_ptr.value)
                if resolved and os.path.isdir(resolved):
                    return Path(resolved)
            finally:
                _ole32.CoTaskMemFree(out_ptr)
    except Exception:
        pass
    return fallback


def _get_downloads_dir() -> Path:
    return _get_known_folder_path(_FOLDERID_DOWNLOADS_STR, Path.home() / "Downloads")


def _open_clipboard_retry(retries: int = 8) -> bool:
    for _ in range(retries):
        if _user32.OpenClipboard(None):
            return True
        time.sleep(0.025)
    return False


def _get_clipboard_unicode() -> Optional[str]:
    if not _open_clipboard_retry():
        return None
    try:
        handle = _user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = _kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr)
        finally:
            _kernel32.GlobalUnlock(handle)
    finally:
        _user32.CloseClipboard()


def _set_clipboard_unicode(text: str) -> None:
    raw = (text + "\x00").encode("utf-16-le")
    hmem = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(raw))
    if not hmem:
        raise OSError("GlobalAlloc falhou ao preparar área de transferência.")
    ptr = _kernel32.GlobalLock(hmem)
    if not ptr:
        _kernel32.GlobalFree(hmem)
        raise OSError("GlobalLock falhou ao preparar área de transferência.")
    try:
        ctypes.memmove(ptr, raw, len(raw))
    finally:
        _kernel32.GlobalUnlock(hmem)

    if not _open_clipboard_retry():
        _kernel32.GlobalFree(hmem)
        raise OSError("Não foi possível abrir a área de transferência.")
    try:
        _user32.EmptyClipboard()
        if not _user32.SetClipboardData(CF_UNICODETEXT, hmem):
            _kernel32.GlobalFree(hmem)
            raise OSError("SetClipboardData falhou.")
    finally:
        _user32.CloseClipboard()


def _send_ctrl_v() -> None:
    _user32.keybd_event(VK_CONTROL, 0, 0, 0)
    time.sleep(0.02)
    _user32.keybd_event(VK_V, 0, 0, 0)
    time.sleep(0.02)
    _user32.keybd_event(VK_V, 0, KEYEVENTF_KEYUP, 0)
    time.sleep(0.02)
    _user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)


def _send_enter() -> None:
    _user32.keybd_event(VK_RETURN, 0, 0, 0)
    time.sleep(0.02)
    _user32.keybd_event(VK_RETURN, 0, KEYEVENTF_KEYUP, 0)


def _focus_app_window_verified(app_name: str) -> tuple[bool, int, str, str]:
    """Find a matching visible window, bring it to foreground, and verify real OS focus."""
    match = _find_matching_window(app_name)
    if match is None:
        fg_hwnd = int(_user32.GetForegroundWindow() or 0)
        return False, 0, "", _get_hwnd_title(fg_hwnd)
    hwnd, matched_title = match
    ok, _fg_hwnd, fg_title = _bring_hwnd_to_front_verified(hwnd)
    return ok, hwnd, matched_title, fg_title


def _focus_app_window(app_name: str) -> bool:
    """Find a visible top-level window matching app_name and bring it to foreground."""
    ok, _hwnd, _matched_title, _fg_title = _focus_app_window_verified(app_name)
    return ok


def _ensure_safe_target_for_input(app: str) -> str:
    """Verify foreground target before typing/sending shortcuts so input never goes to the wrong window."""
    clean_app = (app or "").strip()
    if clean_app:
        focused, hwnd, matched_title, fg_title = _focus_app_window_verified(clean_app)
        if not focused and not hwnd:
            _open_app(clean_app)
            time.sleep(1.4)
            focused, hwnd, matched_title, fg_title = _focus_app_window_verified(clean_app)
        if not focused:
            found_note = f"encontrei '{matched_title}', mas " if matched_title else ""
            fg_note = fg_title or "nenhuma janela"
            raise RuntimeError(
                f"Não consegui confirmar foco em '{clean_app}' ({found_note}o foco ficou em '{fg_note}'). "
                "Nenhuma tecla foi enviada para evitar executar no aplicativo errado."
            )
        time.sleep(0.12)
        return matched_title or clean_app

    fg_hwnd = int(_user32.GetForegroundWindow() or 0)
    fg_title = _get_hwnd_title(fg_hwnd)
    if not fg_title or _is_hud_title(fg_title):
        alt = _find_active_non_hud_window()
        if alt is not None:
            alt_hwnd, alt_title = alt
            ok, _cur_fg, cur_fg_title = _bring_hwnd_to_front_verified(alt_hwnd)
            if ok:
                time.sleep(0.1)
                return alt_title
            raise RuntimeError(
                f"O foco está no HUD do Jarvis e não consegui transferir para '{cur_fg_title or alt_title}'."
            )
    return fg_title or "janela ativa"


def _type_text(text: str, app: str = "", press_enter: bool = False) -> str:
    """Paste Unicode text via clipboard into a focus-verified target or active non-HUD window."""
    if not text:
        return "Nenhum texto informado para digitar."

    target_note = _ensure_safe_target_for_input(app)

    prev_clip = _get_clipboard_unicode()
    _set_clipboard_unicode(text)
    time.sleep(0.05)
    _send_ctrl_v()
    if press_enter:
        time.sleep(0.06)
        _send_enter()
    time.sleep(0.14)
    if prev_clip is not None:
        try:
            _set_clipboard_unicode(prev_clip)
        except Exception:
            pass

    preview = text if len(text) <= 80 else text[:77] + "..."
    enter_note = " e pressionei Enter" if press_enter else ""
    return f'Digitei em "{target_note}"{enter_note}: "{preview}"'


def _key_down(vk: int) -> None:
    flags = KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED_VKS else 0
    _user32.keybd_event(vk, 0, flags, 0)


def _key_up(vk: int) -> None:
    flags = (KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED_VKS else 0) | KEYEVENTF_KEYUP
    _user32.keybd_event(vk, 0, flags, 0)


def _tap_key_combo(modifiers: List[int], main_vk: int, times: int = 1) -> None:
    for _ in range(max(1, times)):
        for mod in modifiers:
            _key_down(mod)
            time.sleep(0.015)
        _key_down(main_vk)
        time.sleep(0.02)
        _key_up(main_vk)
        time.sleep(0.015)
        for mod in reversed(modifiers):
            _key_up(mod)
            time.sleep(0.015)


def _resolve_key_token(token: str) -> Optional[int]:
    tok = token.strip().lower()
    if not tok:
        return None
    if tok in _NAMED_VK_MAP:
        return _NAMED_VK_MAP[tok]
    if tok in _MODIFIER_VK_MAP:
        return _MODIFIER_VK_MAP[tok]
    if len(tok) == 1:
        ch = tok.upper()
        if "A" <= ch <= "Z" or "0" <= ch <= "9":
            return ord(ch)
    return None


def _press_key(combo: str, app: str = "") -> str:
    """Press a keyboard key or shortcut combo (e.g. 'enter', 'ctrl+z', 'alt+tab', 'f5')."""
    raw = (combo or "").strip()
    if not raw:
        return "Nenhuma tecla informada para pressionar."

    parts = [p.strip().lower() for p in re.split(r"\+", raw) if p.strip()]
    if not parts:
        return f"Tecla inválida: '{raw}'."

    modifiers: List[int] = []
    for mod_tok in parts[:-1]:
        mod_vk = _MODIFIER_VK_MAP.get(mod_tok)
        if mod_vk is None:
            return f"Modificador de tecla não reconhecido: '{mod_tok}' em '{raw}'."
        if mod_vk not in modifiers:
            modifiers.append(mod_vk)

    main_vk = _resolve_key_token(parts[-1])
    if main_vk is None:
        return f"Tecla não reconhecida: '{parts[-1]}' em '{raw}'."

    target_note = _ensure_safe_target_for_input(app)

    _tap_key_combo(modifiers, main_vk, times=1)
    return f"Pressionei '{raw}' em \"{target_note}\"."


def _erase_text(mode: str = "word", app: str = "") -> str:
    """Erase text in a focus-verified target or active window."""
    target_note = _ensure_safe_target_for_input(app)

    spec = (mode or "word").strip().lower()
    if spec in ("undo", "desfazer"):
        _tap_key_combo([VK_CONTROL], VK_Z)
        return f"Desfiz a última alteração (Ctrl+Z) em {target_note}."
    if spec in ("all", "tudo", "todo", "limpar"):
        _tap_key_combo([VK_CONTROL], VK_A)
        time.sleep(0.04)
        _tap_key_combo([], VK_BACK)
        return f"Apaguei todo o texto selecionado em {target_note}."
    if spec in ("line", "linha"):
        _tap_key_combo([], VK_END)
        time.sleep(0.025)
        _tap_key_combo([VK_SHIFT], VK_HOME)
        time.sleep(0.03)
        _tap_key_combo([], VK_BACK)
        return f"Apaguei a linha atual em {target_note}."
    if spec.isdigit():
        count = max(1, min(200, int(spec)))
        _tap_key_combo([], VK_BACK, times=count)
        return f"Apaguei {count} caractere(s) em {target_note}."

    # Default: "word" / "palavra"
    _tap_key_combo([VK_CONTROL], VK_BACK)
    return f"Apaguei a última palavra em {target_note}."


def _scroll_screen(direction_spec: str = "down", app: str = "") -> str:
    """Scroll vertically at the mouse cursor (or working monitor center if cursor is on Jarvis HUD)."""
    if app.strip():
        _focus_app_window(app)

    raw = (direction_spec or "down").strip().lower()
    tokens = raw.split()
    direction = "down"
    notches = 4
    for tok in tokens:
        if tok in ("up", "cima", "subir", "para_cima"):
            direction = "up"
        elif tok in ("down", "baixo", "descer", "para_baixo"):
            direction = "down"
        elif tok.isdigit():
            notches = max(1, min(30, int(tok)))

    try:
        from openjarvis.tools.desktop_vision import (
            _get_root_window_at_point,
            _get_window_title,
            _is_jarvis_hud_title,
            ensure_dpi_aware,
            get_cursor_pos,
            select_monitor,
        )

        ensure_dpi_aware()
        cx, cy = get_cursor_pos()
        under_title = _get_window_title(_get_root_window_at_point(cx, cy))
        if _is_jarvis_hud_title(under_title):
            mon = select_monitor("cursor")
            center_x = int(mon["left"] + mon["width"] // 2)
            center_y = int(mon["top"] + mon["height"] // 2)
            _user32.SetCursorPos(center_x, center_y)
            time.sleep(0.03)
    except Exception:
        pass

    delta = (WHEEL_DELTA * notches) if direction == "up" else (-WHEEL_DELTA * notches)
    _user32.mouse_event(
        MOUSEEVENTF_WHEEL,
        0,
        0,
        ctypes.c_uint32(delta).value,
        0,
    )
    dir_pt = "para cima" if direction == "up" else "para baixo"
    return f"Rolei a tela {dir_pt} ({notches} níveis)."


def _is_hud_title(title: str) -> bool:
    low = (title or "").strip().lower()
    return ("openjarvis" in low) or ("j.a.r.v.i.s" in low)


def _get_hwnd_title(hwnd: int) -> str:
    if not hwnd:
        return ""
    length = _user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    _user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value.strip()


def _get_hwnd_proc_name(hwnd: int) -> str:
    if not hwnd:
        return ""
    try:
        import psutil
    except ImportError:
        return ""
    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ""
    try:
        return psutil.Process(pid.value).name().lower()
    except Exception:
        return ""


def _verify_foreground_hwnd(target_hwnd: int) -> tuple[bool, int, str]:
    """Check whether *target_hwnd* (or same non-HUD process) actually owns OS foreground."""
    fg = int(_user32.GetForegroundWindow() or 0)
    fg_title = _get_hwnd_title(fg)
    if not target_hwnd or not fg:
        return False, fg, fg_title
    if fg == target_hwnd:
        return True, fg, fg_title

    t_pid = wintypes.DWORD(0)
    f_pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(target_hwnd, ctypes.byref(t_pid))
    _user32.GetWindowThreadProcessId(fg, ctypes.byref(f_pid))
    if t_pid.value and f_pid.value == t_pid.value and not _is_hud_title(fg_title):
        return True, fg, fg_title
    return False, fg, fg_title


def _bring_hwnd_to_front_verified(hwnd: int) -> tuple[bool, int, str]:
    """Bring *hwnd* to foreground and confirm OS focus actually switched."""
    if not hwnd or not _user32.IsWindow(hwnd):
        fg = int(_user32.GetForegroundWindow() or 0)
        return False, fg, _get_hwnd_title(fg)

    _bring_hwnd_to_front(hwnd)
    ok, fg, fg_title = _verify_foreground_hwnd(hwnd)
    if ok:
        return True, fg, fg_title

    # Second attempt: brief ALT key unlock trick allowed by Win32 foreground lock rules
    try:
        _user32.keybd_event(VK_MENU, 0, 0, 0)
        _user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(0.03)
        _user32.SetForegroundWindow(hwnd)
        _user32.BringWindowToTop(hwnd)
        time.sleep(0.12)
    except Exception:
        pass
    return _verify_foreground_hwnd(hwnd)


def _bring_hwnd_to_front(hwnd: int) -> None:
    if not hwnd:
        return
    if _user32.IsIconic(hwnd):
        _user32.ShowWindow(hwnd, SW_RESTORE)
    else:
        _user32.ShowWindow(hwnd, SW_SHOWNORMAL)

    fore_hwnd = _user32.GetForegroundWindow()
    cur_tid = _kernel32.GetCurrentThreadId()
    fore_tid = _user32.GetWindowThreadProcessId(fore_hwnd, None) if fore_hwnd else 0
    attached = False
    if fore_tid and fore_tid != cur_tid:
        attached = bool(_user32.AttachThreadInput(cur_tid, fore_tid, True))
    try:
        _user32.SetForegroundWindow(hwnd)
        _user32.BringWindowToTop(hwnd)
    finally:
        if attached:
            _user32.AttachThreadInput(cur_tid, fore_tid, False)
    time.sleep(0.14)


def _find_matching_window(app_name: str) -> Optional[tuple[int, str]]:
    """Find a visible top-level window matching app_name, prioritizing real process name over accidental tab titles."""
    low = app_name.strip().lower()
    if not low:
        return None
    allow_jarvis = "jarvis" in low

    alias_keywords: Dict[str, List[str]] = {
        "bloco de notas": ["notepad", "bloco de notas", "sem título"],
        "notepad": ["notepad", "bloco de notas", "sem título"],
        "antigravity": ["antigravity"],
        "vscode": ["visual studio code", "code"],
        "vs code": ["visual studio code", "code"],
        "code": ["visual studio code", "code"],
        "whatsapp": ["whatsapp"],
        "discord": ["discord"],
        "chrome": ["google chrome", "chrome"],
        "google": ["google chrome", "chrome"],
        "edge": ["microsoft edge", "edge", "msedge"],
        "brave": ["brave"],
        "firefox": ["firefox", "mozilla firefox"],
        "opera": ["opera"],
        "spotify": ["spotify"],
        "obsidian": ["obsidian"],
        "word": ["word", "winword"],
        "excel": ["excel"],
        "calculadora": ["calculadora", "calculator", "calc"],
        "calculator": ["calculadora", "calculator", "calc"],
        "explorador": ["explorador de arquivos", "file explorer", "explorer"],
        "terminal": ["terminal", "powershell", "cmd", "windowsterminal"],
        "powershell": ["powershell", "terminal"],
        "cmd": ["cmd", "prompt de comando"],
    }
    keywords: List[str] = [low]
    for k, vals in alias_keywords.items():
        if k == low or (len(low) >= 2 and (k in low or low in k)):
            keywords.extend(vals)
    keywords = list(dict.fromkeys(keywords))

    proc_hints: List[str] = []
    for k, exes in _APP_PROCESS_HINTS.items():
        if k == low or (len(low) >= 2 and (k in low or low in k)):
            proc_hints.extend(exes)
    proc_hints = list(dict.fromkeys(proc_hints))

    proc_matches: List[tuple[int, str]] = []
    title_matches: List[tuple[int, str]] = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not _user32.IsWindowVisible(hwnd):
            return True
        title = _get_hwnd_title(hwnd)
        if not title:
            return True
        if not allow_jarvis and _is_hud_title(title):
            return True
        title_low = title.lower()
        pname = _get_hwnd_proc_name(hwnd)
        if pname and (
            any(ph == pname or ph in pname for ph in proc_hints)
            or any(len(kw) >= 3 and kw in pname for kw in keywords)
        ):
            proc_matches.append((int(hwnd), title))
            return True
        if any(kw in title_low for kw in keywords):
            title_matches.append((int(hwnd), title))
        return True

    _user32.EnumWindows(EnumWindowsProc(_cb), 0)
    if proc_matches:
        return proc_matches[0]
    if title_matches:
        return title_matches[0]
    return None


def _find_active_non_hud_window() -> Optional[tuple[int, str]]:
    """Return the foreground window if it is not the Jarvis HUD, else the topmost visible non-HUD window."""
    skip_titles = {
        "program manager",
        "windows input experience",
        "microsoft text input application",
        "configurações",
    }
    fg = int(_user32.GetForegroundWindow() or 0)
    if fg and _user32.IsWindowVisible(fg):
        fg_title = _get_hwnd_title(fg)
        if fg_title and not _is_hud_title(fg_title) and fg_title.lower() not in skip_titles:
            return (fg, fg_title)

    found: List[tuple[int, str]] = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not _user32.IsWindowVisible(hwnd):
            return True
        title = _get_hwnd_title(hwnd)
        if not title:
            return True
        if _is_hud_title(title) or title.lower() in skip_titles:
            return True
        found.append((int(hwnd), title))
        return False

    _user32.EnumWindows(EnumWindowsProc(_cb), 0)
    return found[0] if found else None


def _is_real_browser_window(hwnd: int, title: str) -> bool:
    if not hwnd or not title or _is_hud_title(title):
        return False
    pname = _get_hwnd_proc_name(hwnd)
    if pname:
        return pname in _BROWSER_PROCS
    tlow = title.lower()
    return any(hint in tlow for hint in _BROWSER_TITLE_HINTS)


def _find_browser_window() -> Optional[tuple[int, str]]:
    """Find a visible real browser window whose title does NOT contain OpenJarvis / J.A.R.V.I.S."""
    fg = int(_user32.GetForegroundWindow() or 0)
    if fg and _user32.IsWindowVisible(fg):
        fg_title = _get_hwnd_title(fg)
        if _is_real_browser_window(fg, fg_title):
            return (fg, fg_title)

    found: List[tuple[int, str]] = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not _user32.IsWindowVisible(hwnd):
            return True
        title = _get_hwnd_title(hwnd)
        if _is_real_browser_window(int(hwnd), title):
            found.append((int(hwnd), title))
            return False
        return True

    _user32.EnumWindows(EnumWindowsProc(_cb), 0)
    return found[0] if found else None


_BROWSER_ACTION_MAP: Dict[str, tuple[List[int], int, str]] = {
    "close_tab": ([VK_CONTROL], ord("W"), "Aba fechada"),
    "new_tab": ([VK_CONTROL], ord("T"), "Nova aba aberta"),
    "reopen_tab": ([VK_CONTROL, VK_SHIFT], ord("T"), "Aba reaberta"),
    "next_tab": ([VK_CONTROL], VK_TAB, "Avancei para a próxima aba"),
    "prev_tab": ([VK_CONTROL, VK_SHIFT], VK_TAB, "Voltei para a aba anterior"),
    "refresh": ([VK_CONTROL], ord("R"), "Página atualizada"),
    "back": ([VK_MENU], VK_LEFT, "Voltei para a página anterior"),
    "forward": ([VK_MENU], VK_RIGHT, "Avancei para a próxima página"),
    "address_bar": ([VK_CONTROL], ord("L"), "Barra de endereço focada"),
}


def _browser_action(command: str) -> str:
    """Focus a real non-Jarvis browser window and execute the requested browser tab/navigation shortcut."""
    cmd = (command or "").strip().lower()
    if cmd not in _BROWSER_ACTION_MAP:
        valid = ", ".join(_BROWSER_ACTION_MAP.keys())
        return f"Ação de navegador não reconhecida: '{command}'. Use uma de: {valid}."

    browser = _find_browser_window()
    if browser is None:
        return "Nenhuma janela de navegador aberta encontrada (fora do HUD do Jarvis)."

    hwnd, title = browser
    _bring_hwnd_to_front(hwnd)
    modifiers, vk, label = _BROWSER_ACTION_MAP[cmd]
    _tap_key_combo(modifiers, vk, times=1)
    return f"{label} ({title})."


def _close_app(target: str = "active") -> str:
    """Gracefully close a target app/window via WM_CLOSE, protecting Jarvis HUD unless explicitly named."""
    q = (target or "active").strip()
    low = q.lower()
    if low in ("", "active", "atual", "janela", "janela atual"):
        win = _find_active_non_hud_window()
        if win is None:
            return "Nenhuma janela ativa encontrada para fechar."
    else:
        win = _find_matching_window(q)
        if win is None:
            return f"Não encontrei nenhuma janela aberta de '{q}' para fechar."

    hwnd, title = win
    _user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    for _ in range(4):
        time.sleep(0.08)
        if not _user32.IsWindow(hwnd) or not _user32.IsWindowVisible(hwnd):
            return f"Janela '{title}' fechada."
    return (
        f"Enviei comando de fechar para '{title}', mas a janela permaneceu aberta "
        "(pode estar pedindo confirmação para salvar ou exigindo encerramento manual)."
    )


def _list_visible_windows(limit: int = 16) -> str:
    """List actually visible top-level desktop windows with exact foreground status."""
    fg = int(_user32.GetForegroundWindow() or 0)
    skip_titles = {
        "program manager",
        "windows input experience",
        "microsoft text input application",
    }
    rows: List[str] = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not _user32.IsWindowVisible(hwnd):
            return True
        title = _get_hwnd_title(hwnd)
        if not title or title.lower() in skip_titles:
            return True
        pname = _get_hwnd_proc_name(hwnd) or "app"
        is_fg = int(hwnd) == fg
        tag = "[ATIVA] " if is_fg else ("[HUD] " if _is_hud_title(title) else "")
        rows.append(f"- {tag}{title} ({pname})")
        return len(rows) < max(1, int(limit))

    _user32.EnumWindows(EnumWindowsProc(_cb), 0)
    if not rows:
        return "Nenhuma janela visível de aplicativo encontrada na tela agora."
    return f"Janelas reais visíveis agora ({len(rows)}):\n" + "\n".join(rows)


def _infer_download_ext(url: str, content_type: str, head_bytes: bytes) -> str:
    ct_low = (content_type or "").split(";", 1)[0].strip().lower()
    ct_map = {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/webp": ".webp",
        "image/gif": ".gif",
        "image/svg+xml": ".svg",
        "image/bmp": ".bmp",
        "image/x-icon": ".ico",
        "application/pdf": ".pdf",
        "text/plain": ".txt",
        "application/json": ".json",
        "text/markdown": ".md",
        "application/zip": ".zip",
    }
    if ct_low in ct_map:
        return ct_map[ct_low]
    if head_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head_bytes.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head_bytes.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if head_bytes.startswith(b"RIFF") and b"WEBP" in head_bytes[:16]:
        return ".webp"
    if head_bytes.startswith(b"%PDF-"):
        return ".pdf"
    path_ext = os.path.splitext(urllib.parse.unquote(urllib.parse.urlparse(url).path))[1].lower()
    if re.fullmatch(r"\.[a-z0-9]{1,6}", path_ext or ""):
        return path_ext
    return ".bin"


def _download_file(url: str, filename: str = "") -> str:
    """Download a direct URL (image/document/file) into Windows' real Downloads folder and verify it on disk."""
    clean_url = (url or "").strip()
    if not clean_url:
        raise ValueError("Informe a URL do arquivo ou imagem em 'target'.")
    if not clean_url.startswith(("http://", "https://")):
        clean_url = f"https://{clean_url}"

    try:
        from openjarvis.security.ssrf import check_ssrf

        check_ssrf(clean_url)
    except ImportError:
        pass

    dl_dir = _get_downloads_dir()
    dl_dir.mkdir(parents=True, exist_ok=True)

    req = urllib.request.Request(
        clean_url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            )
        },
    )
    max_bytes = 50 * 1024 * 1024  # 50 MiB safety cap
    chunks: List[bytes] = []
    total = 0
    content_type = ""
    content_disp = ""
    final_url = clean_url
    with urllib.request.urlopen(req, timeout=20) as resp:
        final_url = resp.geturl() or clean_url
        try:
            from openjarvis.security.ssrf import check_ssrf

            check_ssrf(final_url)
        except ImportError:
            pass
        content_type = str(resp.headers.get("Content-Type") or "")
        content_disp = str(resp.headers.get("Content-Disposition") or "")
        while True:
            buf = resp.read(65536)
            if not buf:
                break
            total += len(buf)
            if total > max_bytes:
                raise ValueError("Arquivo excede o limite de 50 MB para download direto.")
            chunks.append(buf)

    data = b"".join(chunks)
    if not data:
        raise RuntimeError("Download retornou 0 bytes (arquivo vazio).")

    raw_name = (filename or "").strip()
    if not raw_name and content_disp:
        m_cd = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^\r\n";]+)"?', content_disp, flags=re.IGNORECASE)
        if m_cd:
            raw_name = os.path.basename(urllib.parse.unquote(m_cd.group(1).strip()))
    if not raw_name:
        raw_name = os.path.basename(urllib.parse.unquote(urllib.parse.urlparse(final_url).path).rstrip("/"))

    raw_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", raw_name).strip(" .")
    if not raw_name or raw_name.lower() in ("image", "img", "download", "file"):
        raw_name = f"jarvis-download-{datetime.now().strftime('%Y%m%d-%H%M%S')}"

    stem, ext = os.path.splitext(raw_name)
    inferred_ext = _infer_download_ext(final_url, content_type, data[:32])
    if not ext or not re.fullmatch(r"\.[a-z0-9]{1,6}", ext.lower()):
        ext = inferred_ext
    stem = (stem or "jarvis-download")[:80]

    candidate = dl_dir / f"{stem}{ext}"
    idx = 2
    while candidate.exists() and idx <= 999:
        candidate = dl_dir / f"{stem}-{idx}{ext}"
        idx += 1

    with open(candidate, "wb") as fh:
        fh.write(data)

    size_bytes = candidate.stat().st_size
    if size_bytes >= 1024 * 1024:
        size_lbl = f"{size_bytes / (1024 * 1024):.2f} MB"
    elif size_bytes >= 1024:
        size_lbl = f"{size_bytes / 1024:.1f} KB"
    else:
        size_lbl = f"{size_bytes} bytes"

    return (
        f"Download concluído ({size_lbl}) e salvo exatamente em: {candidate} "
        f"(pasta Downloads real: {dl_dir})."
    )


def _list_downloads(limit: int = 8) -> str:
    """List the newest real files inside Windows' known Downloads directory."""
    dl_dir = _get_downloads_dir()
    if not dl_dir.is_dir():
        return f"Pasta de Downloads não encontrada em '{dl_dir}'."

    entries: List[tuple[float, Path, int]] = []
    try:
        for entry in dl_dir.iterdir():
            if not entry.is_file():
                continue
            low_name = entry.name.lower()
            if low_name.endswith((".tmp", ".crdownload", ".part")):
                continue
            try:
                st = entry.stat()
                entries.append((st.st_mtime, entry, int(st.st_size)))
            except OSError:
                continue
    except OSError as exc:
        return f"Não foi possível listar '{dl_dir}': {exc}"

    entries.sort(key=lambda item: item[0], reverse=True)
    top = entries[: max(1, int(limit))]
    if not top:
        return f"Pasta real de Downloads ({dl_dir}) está vazia."

    lines = [f"Pasta real de Downloads do Windows: {dl_dir}"]
    for mtime, p, size_b in top:
        stamp = datetime.fromtimestamp(mtime).strftime("%d/%m %H:%M")
        size_lbl = f"{size_b / 1024:.1f} KB" if size_b >= 1024 else f"{size_b} B"
        lines.append(f"- {p.name} ({size_lbl}, {stamp}) -> {p}")
    return "\n".join(lines)


def _window_control(command: str, app: str = "") -> str:
    """Control window geometry/focus: minimize, maximize, restore, snap_left, snap_right, focus, show_desktop."""
    cmd = (command or "").strip().lower()
    valid = ("minimize", "maximize", "restore", "snap_left", "snap_right", "focus", "show_desktop")
    if cmd not in valid:
        return f"Comando de janela não reconhecido: '{command}'. Use um de: {', '.join(valid)}."

    if cmd == "show_desktop":
        _tap_key_combo([VK_LWIN], ord("D"), times=1)
        return "Mostrando a área de trabalho."

    win = _find_matching_window(app) if app.strip() else _find_active_non_hud_window()
    if win is None:
        return (
            f"Não encontrei a janela '{app.strip()}'."
            if app.strip()
            else "Nenhuma janela ativa encontrada para controlar."
        )

    hwnd, title = win
    if cmd == "focus":
        focused_ok, _fg_hwnd, fg_title = _bring_hwnd_to_front_verified(hwnd)
        if focused_ok:
            return f"Janela '{title}' focada e em primeiro plano."
        return (
            f"Encontrei '{title}', mas o Windows manteve o foco em '{fg_title or 'outra janela'}'."
        )
    if cmd == "minimize":
        _user32.ShowWindow(hwnd, SW_MINIMIZE)
        return f"Janela '{title}' minimizada."
    if cmd == "maximize":
        _bring_hwnd_to_front(hwnd)
        _user32.ShowWindow(hwnd, SW_MAXIMIZE)
        return f"Janela '{title}' maximizada."
    if cmd == "restore":
        _user32.ShowWindow(hwnd, SW_RESTORE)
        return f"Janela '{title}' restaurada."

    # snap_left / snap_right using the window's monitor work area (rcWork)
    _bring_hwnd_to_front(hwnd)
    _user32.ShowWindow(hwnd, SW_RESTORE)
    hmon = _user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    info = _WIN_MONITORINFO()
    info.cbSize = ctypes.sizeof(_WIN_MONITORINFO)
    if hmon and _user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
        work = info.rcWork
        w_left, w_top = int(work.left), int(work.top)
        w_width = max(200, int(work.right - work.left))
        w_height = max(200, int(work.bottom - work.top))
    else:
        w_left, w_top, w_width, w_height = 0, 0, 1920, 1040

    half_w = w_width // 2
    if cmd == "snap_left":
        _user32.SetWindowPos(hwnd, 0, w_left, w_top, half_w, w_height, SWP_NOZORDER | SWP_SHOWWINDOW)
        return f"Janela '{title}' ajustada à esquerda."
    _user32.SetWindowPos(
        hwnd,
        0,
        w_left + half_w,
        w_top,
        w_width - half_w,
        w_height,
        SWP_NOZORDER | SWP_SHOWWINDOW,
    )
    return f"Janela '{title}' ajustada à direita."


def _search_web(query: str) -> str:
    """Open a visible Google Search for query in the default browser."""
    q = (query or "").strip()
    if not q:
        return "Nenhum termo informado para pesquisar na web."
    url = f"https://www.google.com/search?q={urllib.parse.quote(q)}"
    _open_visible(url)
    return f"Pesquisando '{q}' no Google."


def _open_visible(target: str, params: Optional[str] = None) -> None:
    """Open a file, app, URI, or URL visibly in the foreground even from a hidden daemon."""
    ret = ctypes.windll.shell32.ShellExecuteW(None, "open", target, params, None, SW_SHOWNORMAL)
    if ret <= 32:
        raise OSError(f"ShellExecuteW failed with code {ret} for '{target}'")


def _popen_visible(args: List[str]) -> None:
    """Spawn a Windows GUI process forcing SW_SHOWNORMAL so it never inherits SW_HIDE."""
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = SW_SHOWNORMAL
    subprocess.Popen(args, startupinfo=si, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)


def _press_vk(vk_code: int, times: int = 1) -> None:
    user32 = ctypes.windll.user32
    for _ in range(times):
        user32.keybd_event(vk_code, 0, KEYEVENTF_EXTENDEDKEY, 0)
        user32.keybd_event(vk_code, 0, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)


def _find_start_menu_shortcut(query: str) -> Optional[str]:
    """Search Windows Start Menu .lnk shortcuts matching query."""
    q = query.lower().strip()
    if not q:
        return None
    roots = [
        os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs"),
        r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs",
    ]
    best_match: Optional[str] = None
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        for path in glob.glob(os.path.join(root, "**", "*.lnk"), recursive=True):
            name = os.path.splitext(os.path.basename(path))[0].lower()
            if name == q:
                return path
            if q in name and best_match is None:
                best_match = path
    return best_match


def _get_spotify_window() -> Optional[tuple[int, str]]:
    """Return (hwnd, title) of the visible Spotify Desktop window if running."""
    try:
        import psutil
    except ImportError:
        psutil = None

    found: List[tuple[int, str]] = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not _user32.IsWindowVisible(hwnd):
            return True
        length = _user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True
        if psutil is not None:
            pid = wintypes.DWORD(0)
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            try:
                if psutil.Process(pid.value).name().lower() == "spotify.exe":
                    found.append((hwnd, title))
                    return False
            except Exception:
                pass
        elif "spotify" in title.lower():
            found.append((hwnd, title))
            return False
        return True

    _user32.EnumWindows(EnumWindowsProc(_cb), 0)
    return found[0] if found else None


def _is_spotify_playing_title(title: str) -> bool:
    low = (title or "").strip().lower()
    return bool(low) and low not in ("spotify", "spotify free", "spotify premium")


def _send_ctrl_k() -> None:
    _user32.keybd_event(VK_CONTROL, 0, 0, 0)
    time.sleep(0.02)
    _user32.keybd_event(VK_K, 0, 0, 0)
    time.sleep(0.02)
    _user32.keybd_event(VK_K, 0, KEYEVENTF_KEYUP, 0)
    time.sleep(0.02)
    _user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)


def _spotify_uia_click_play(
    prefer_playlist: bool = False,
    allow_hero_play: bool = False,
) -> Optional[str]:
    """Use Windows UIAutomation to click the Play button inside Spotify Desktop search/detail view."""
    ps_prefix = (
        f"$preferPlaylist = {'$true' if prefer_playlist else '$false'}\n"
        f"$allowHero = {'$true' if allow_hero_play else '$false'}\n"
    )
    ps_body = r"""
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public class SpotifyClickHelper {
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
    [DllImport("user32.dll")] public static extern void mouse_event(uint dwFlags, uint dx, uint dy, uint dwData, UIntPtr dwExtraInfo);
}
"@ -ErrorAction SilentlyContinue

$p = Get-Process Spotify -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
if (-not $p) { exit 0 }

$el = [System.Windows.Automation.AutomationElement]::FromHandle($p.MainWindowHandle)
if (-not $el) { exit 0 }

$winRect = $el.Current.BoundingRectangle
$winTop = $winRect.Top
$winBottom = $winRect.Bottom

$cond = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
    [System.Windows.Automation.ControlType]::Button
)
$btns = $el.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
if ($btns.Count -lt 5) {
    Start-Sleep -Milliseconds 600
    $btns = $el.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
}

$specific = New-Object System.Collections.ArrayList
$hero = New-Object System.Collections.ArrayList

foreach ($b in $btns) {
    try {
        if ($b.Current.IsOffscreen) { continue }
        $r = $b.Current.BoundingRectangle
        if ([double]::IsNaN($r.Top) -or [double]::IsInfinity($r.Top) -or $r.Width -le 0 -or $r.Height -le 0) { continue }
        if ($r.Top -le ($winTop + 50) -or $r.Top -ge ($winBottom - 135)) { continue }
        $name = [string]$b.Current.Name
        if ([string]::IsNullOrWhiteSpace($name)) { continue }
        $trimmed = $name.Trim()
        if ($trimmed -match '(?i)(dispositivo|device|fila|queue|aleat[oó]rio|shuffle|repetir|repeat)') { continue }
        if ($trimmed -match '(?i)^(Tocar|Reproduzir|Play)\s+.+') {
            [void]$specific.Add($b)
        } elseif ($allowHero -and $trimmed -match '(?i)^(Tocar|Reproduzir|Play)$') {
            [void]$hero.Add($b)
        }
    } catch {}
}

$target = $null
if ($specific.Count -gt 0) {
    if ($preferPlaylist) {
        foreach ($cand in $specific) {
            if ($cand.Current.Name -match '(?i)playlist') {
                $target = $cand
                break
            }
        }
    }
    if (-not $target) {
        $target = $specific[0]
    }
} elseif ($hero.Count -gt 0) {
    $target = $hero[0]
}

if (-not $target) { exit 0 }

$btnName = $target.Current.Name
$invoked = $false
try {
    $pat = $null
    if ($target.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pat)) {
        ([System.Windows.Automation.InvokePattern]$pat).Invoke()
        $invoked = $true
    }
} catch {}

if (-not $invoked) {
    try {
        $rect = $target.Current.BoundingRectangle
        $cx = [int]($rect.Left + $rect.Width / 2)
        $cy = [int]($rect.Top + $rect.Height / 2)
        [SpotifyClickHelper]::SetCursorPos($cx, $cy) | Out-Null
        Start-Sleep -Milliseconds 40
        [SpotifyClickHelper]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
        Start-Sleep -Milliseconds 30
        [SpotifyClickHelper]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
        $invoked = $true
    } catch {}
}

if ($invoked) {
    Write-Output $btnName
}
"""
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_prefix + ps_body],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        out = (res.stdout or "").strip()
        return out.splitlines()[-1].strip() if out else None
    except Exception:
        return None


def _spotify_quick_search_play(query: str) -> bool:
    """Fallback using Spotify Ctrl+K Quick Search overlay + Enter + hero Play click."""
    if not _focus_app_window("spotify"):
        return False
    _send_ctrl_k()
    time.sleep(0.45)

    prev_clip = _get_clipboard_unicode()
    try:
        _set_clipboard_unicode(query)
        time.sleep(0.08)
        _send_ctrl_v()
        time.sleep(1.25)
        _send_enter()
    finally:
        if prev_clip is not None:
            try:
                _set_clipboard_unicode(prev_clip)
            except Exception:
                pass

    time.sleep(1.0)
    cur_win = _get_spotify_window()
    if cur_win and _is_spotify_playing_title(cur_win[1]):
        return True

    _spotify_uia_click_play(
        prefer_playlist="playlist" in query.lower(),
        allow_hero_play=True,
    )
    time.sleep(0.9)
    cur_win = _get_spotify_window()
    return bool(cur_win and _is_spotify_playing_title(cur_win[1]))


def _open_spotify(query: str = "") -> str:
    clean_query = query.strip()
    stripped = re.sub(
        r"^(?:tocar|toca|reproduzir|colocar|coloca|ouvir|play)\s+",
        "",
        clean_query,
        flags=re.IGNORECASE,
    ).strip()
    if stripped:
        clean_query = stripped
    stripped_tail = re.sub(r"\s+no\s+spotify$", "", clean_query, flags=re.IGNORECASE).strip()
    if stripped_tail:
        clean_query = stripped_tail

    prev_win = _get_spotify_window()
    was_running = prev_win is not None
    prev_title = prev_win[1] if prev_win else ""

    if not clean_query:
        try:
            _open_visible("spotify:")
            return "Abrindo o Spotify."
        except OSError:
            _open_visible("https://open.spotify.com")
            return "Abrindo Spotify Web."

    def _wait_spotify(timeout_s: float) -> Optional[tuple[int, str]]:
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            win = _get_spotify_window()
            if win is not None:
                return win
            time.sleep(0.4)
        return _get_spotify_window()

    def _started_playing(win: Optional[tuple[int, str]]) -> bool:
        return bool(
            win
            and _is_spotify_playing_title(win[1])
            and (win[1] != prev_title or not _is_spotify_playing_title(prev_title))
        )

    low_q = clean_query.lower()
    if low_q in ("curtidas", "músicas curtidas", "musicas curtidas", "liked songs", "liked"):
        try:
            _open_visible("spotify:collection:tracks")
        except OSError:
            _open_visible("https://open.spotify.com/collection/tracks")
            return "Abrindo Músicas Curtidas no Spotify Web."

        _wait_spotify(12.0 if not was_running else 2.0)
        time.sleep(2.2 if not was_running else 1.2)
        _focus_app_window("spotify")
        clicked = _spotify_uia_click_play(allow_hero_play=True)
        time.sleep(1.0)
        cur_win = _get_spotify_window()
        if not _started_playing(cur_win):
            _press_vk(VK_MEDIA_PLAY_PAUSE)
            time.sleep(0.9)
            cur_win = _get_spotify_window()
        if cur_win and (_started_playing(cur_win) or (_is_spotify_playing_title(cur_win[1]) and clicked)):
            return f"Tocando suas Músicas Curtidas no Spotify ({cur_win[1]})."
        return "Abri suas Músicas Curtidas no Spotify."

    prefer_playlist = "playlist" in low_q
    uri = f"spotify:search:{urllib.parse.quote(clean_query)}"
    try:
        _open_visible(uri)
    except OSError:
        _open_visible(f"https://open.spotify.com/search/{urllib.parse.quote(clean_query)}")
        return f"Abrindo Spotify Web para buscar '{clean_query}'."

    _wait_spotify(12.0 if not was_running else 2.0)
    time.sleep(2.8 if not was_running else 1.6)
    _focus_app_window("spotify")

    clicked = _spotify_uia_click_play(prefer_playlist=prefer_playlist)
    time.sleep(1.1)
    cur_win = _get_spotify_window()

    if not _started_playing(cur_win):
        _spotify_quick_search_play(clean_query)
        time.sleep(1.0)
        cur_win = _get_spotify_window()

    if not _started_playing(cur_win):
        clicked2 = _spotify_uia_click_play(
            prefer_playlist=prefer_playlist,
            allow_hero_play=True,
        )
        clicked = clicked or clicked2
        time.sleep(0.8)
        cur_win = _get_spotify_window()

    if cur_win and (_started_playing(cur_win) or (_is_spotify_playing_title(cur_win[1]) and clicked)):
        return f"Tocando '{cur_win[1]}' no Spotify."
    return f"Abri a busca por '{clean_query}' no Spotify, mas não consegui confirmar o play automático."


def _play_youtube(query: str) -> str:
    encoded = urllib.parse.quote(query)
    search_url = f"https://www.youtube.com/results?search_query={encoded}"
    try:
        req = urllib.request.Request(
            search_url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
        match = re.search(r'"videoId":"([a-zA-Z0-9_-]{11})"', html)
        if match:
            video_url = f"https://www.youtube.com/watch?v={match.group(1)}"
            _open_visible(video_url)
            return f"Reproduzindo '{query}' no YouTube ({video_url})."
    except Exception:
        pass
    _open_visible(search_url)
    return f"Abrindo busca por '{query}' no YouTube."


def _find_start_app_id(query: str) -> Optional[tuple[str, str]]:
    """Search installed Windows Start Menu & Microsoft Store (UWP) apps via Get-StartApps."""
    q = query.lower().strip()
    if not q:
        return None
    try:
        out = subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-StartApps | ConvertTo-Json -Compress",
            ],
            text=True,
            timeout=6,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        items = json.loads(out)
        if isinstance(items, dict):
            items = [items]
        best: Optional[tuple[str, str]] = None
        for item in items:
            name = str(item.get("Name", "")).strip()
            app_id = str(item.get("AppID", "")).strip()
            if not name or not app_id:
                continue
            low = name.lower()
            if low == q:
                return (name, app_id)
            if q in low and best is None:
                best = (name, app_id)
        return best
    except Exception:
        return None


def _wait_for_matching_window(target: str, timeout_s: float = 1.0) -> Optional[tuple[int, str]]:
    deadline = time.monotonic() + max(0.2, float(timeout_s))
    while time.monotonic() < deadline:
        match = _find_matching_window(target)
        if match is not None:
            return match
        time.sleep(0.15)
    return _find_matching_window(target)


def _open_antigravity() -> str:
    existing = _find_matching_window("antigravity")
    if existing is not None:
        hwnd, title = existing
        ok, _fg, fg_title = _bring_hwnd_to_front_verified(hwnd)
        if ok:
            return f"Foquei o Antigravity já aberto na tela ('{title}')."
        return f"Antigravity já está aberto ('{title}'), mas o foco ativo ficou em '{fg_title}'."

    candidates = [
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Antigravity\Antigravity.exe"),
        os.path.expandvars(r"%PROGRAMFILES%\Antigravity\Antigravity.exe"),
        shutil.which("antigravity") or "",
    ]
    for exe in candidates:
        if exe and os.path.isfile(exe):
            _popen_visible([exe])
            win = _wait_for_matching_window("antigravity", timeout_s=1.2)
            if win is not None:
                return f"Abri o Antigravity e a janela já está visível ('{win[1]}')."
            return "Iniciei o Antigravity, mas a janela ainda está carregando."

    shortcut = _find_start_menu_shortcut("antigravity")
    if shortcut:
        _open_visible(shortcut)
        win = _wait_for_matching_window("antigravity", timeout_s=1.2)
        if win is not None:
            return f"Abri o Antigravity e a janela já está visível ('{win[1]}')."
        return "Iniciei o Antigravity pelo atalho do Windows, mas a janela ainda está abrindo."

    raise FileNotFoundError("Não encontrei o executável nem o atalho do Antigravity instalado.")


def _open_app(target: str) -> str:
    low = target.lower().strip()
    aliases = {
        "antigravity": lambda: _open_antigravity(),
        "spotify": lambda: _open_spotify(),
        "calculadora": lambda: (_popen_visible(["calc.exe"]), "Solicitei a abertura da Calculadora.")[1],
        "calculator": lambda: (_popen_visible(["calc.exe"]), "Solicitei a abertura da Calculadora.")[1],
        "bloco de notas": lambda: (_popen_visible(["notepad.exe"]), "Solicitei a abertura do Bloco de Notas.")[1],
        "notepad": lambda: (_popen_visible(["notepad.exe"]), "Solicitei a abertura do Bloco de Notas.")[1],
        "explorador": lambda: (_popen_visible(["explorer.exe"]), "Solicitei a abertura do Explorador de Arquivos.")[1],
        "arquivos": lambda: (_popen_visible(["explorer.exe"]), "Solicitei a abertura do Explorador de Arquivos.")[1],
        "youtube": lambda: (_open_visible("https://www.youtube.com"), "Solicitei a abertura do YouTube no navegador.")[1],
        "whatsapp": lambda: (_open_visible("https://web.whatsapp.com"), "Solicitei a abertura do WhatsApp Web no navegador.")[1],
        "chrome": lambda: (_open_visible("chrome"), "Solicitei a abertura do Google Chrome.")[1],
        "edge": lambda: (_open_visible("msedge"), "Solicitei a abertura do Microsoft Edge.")[1],
        "configuracoes": lambda: (_open_visible("ms-settings:"), "Solicitei a abertura das Configurações do Windows.")[1],
        "configurações": lambda: (_open_visible("ms-settings:"), "Solicitei a abertura das Configurações do Windows.")[1],
    }
    for key, fn in aliases.items():
        if key == low or key in low:
            res = fn()
            if key in ("calculadora", "calculator", "bloco de notas", "notepad", "explorador", "arquivos", "chrome", "edge"):
                win = _wait_for_matching_window(key, timeout_s=0.9)
                if win is not None:
                    return f"Abri e confirmei na tela: '{win[1]}'."
            return res

    shortcut = _find_start_menu_shortcut(low)
    if shortcut:
        _open_visible(shortcut)
        app_title = os.path.splitext(os.path.basename(shortcut))[0]
        win = _wait_for_matching_window(low, timeout_s=1.0)
        if win is not None:
            return f"Abri {app_title} e confirmei a janela na tela ('{win[1]}')."
        return f"Iniciei {app_title}, mas ainda não detectei a janela visível na tela (pode estar carregando)."

    uwp = _find_start_app_id(low)
    if uwp:
        app_title, app_id = uwp
        _popen_visible(["explorer.exe", f"shell:AppsFolder\\{app_id}"])
        win = _wait_for_matching_window(app_title, timeout_s=1.0)
        if win is not None:
            return f"Abri {app_title} e confirmei na tela ('{win[1]}')."
        return f"Iniciei {app_title}, mas ainda não detectei a janela visível na tela."

    try:
        _open_visible(target)
        win = _wait_for_matching_window(target, timeout_s=0.9)
        if win is not None:
            return f"Abri '{win[1]}' e confirmei na tela."
        return f"Solicitei a abertura de '{target}', mas não confirmei uma janela visível na tela ainda."
    except OSError:
        return f"Não encontrei o aplicativo '{target}' instalado no Windows."


def _media_control(command: str) -> str:
    cmd = command.lower().strip()
    if cmd in ("play", "pause", "play_pause", "pausar", "tocar"):
        _press_vk(VK_MEDIA_PLAY_PAUSE)
        return "Alternando play/pause da mídia."
    if cmd in ("next", "proxima", "próxima", "pular"):
        _press_vk(VK_MEDIA_NEXT_TRACK)
        return "Pulando para a próxima faixa."
    if cmd in ("previous", "prev", "anterior", "voltar"):
        _press_vk(VK_MEDIA_PREV_TRACK)
        return "Voltando para a faixa anterior."
    if cmd in ("volume_up", "aumentar", "subir"):
        _press_vk(VK_VOLUME_UP, times=5)
        return "Aumentando o volume."
    if cmd in ("volume_down", "diminuir", "abaixar"):
        _press_vk(VK_VOLUME_DOWN, times=5)
        return "Diminuindo o volume."
    if cmd in ("mute", "mutar", "silenciar"):
        _press_vk(VK_VOLUME_MUTE)
        return "Alternando modo mudo."
    return f"Comando de mídia não reconhecido: {command}"


_MODES_FILE = os.path.expanduser("~/.openjarvis/modes.json")

DEFAULT_MODES: List[Dict[str, Any]] = [
    {
        "id": "foco",
        "name": "Modo Foco",
        "icon": "🎯",
        "apps": ["Visual Studio Code", "spotify"],
        "youtube_query": "",
        "description": "Abre VS Code e Spotify para foco total",
    },
    {
        "id": "estudo",
        "name": "Modo Estudo",
        "icon": "📚",
        "apps": ["Obsidian", "chrome"],
        "youtube_query": "lofi hip hop radio beats to relax study to",
        "description": "Abre Obsidian, Chrome e música lo-fi no YouTube",
    },
    {
        "id": "musica",
        "name": "Modo Música",
        "icon": "🎵",
        "apps": ["spotify"],
        "youtube_query": "",
        "description": "Abre o Spotify pronto para tocar",
    },
    {
        "id": "trabalho",
        "name": "Modo Trabalho",
        "icon": "💼",
        "apps": ["chrome", "whatsapp", "bloco de notas"],
        "youtube_query": "",
        "description": "Abre navegador, WhatsApp Web e Bloco de Notas",
    },
]


def load_modes() -> List[Dict[str, Any]]:
    if os.path.isfile(_MODES_FILE):
        try:
            with open(_MODES_FILE, "r", encoding="utf-8") as fh:
                data = json.load(fh)
                if isinstance(data, list) and data:
                    return data
        except Exception:
            pass
    save_modes(DEFAULT_MODES)
    return list(DEFAULT_MODES)


def save_modes(modes: List[Dict[str, Any]]) -> None:
    os.makedirs(os.path.dirname(_MODES_FILE), exist_ok=True)
    with open(_MODES_FILE, "w", encoding="utf-8") as fh:
        json.dump(modes, fh, ensure_ascii=False, indent=2)


def _local_time_info() -> str:
    """Return exact local system clock, date, weekday (PT-BR), and timezone."""
    now = datetime.now().astimezone()
    weekdays = (
        "segunda-feira",
        "terça-feira",
        "quarta-feira",
        "quinta-feira",
        "sexta-feira",
        "sábado",
        "domingo",
    )
    wd = weekdays[now.weekday()]
    tz_label = now.tzname() or f"UTC{now.strftime('%z')}"
    return (
        f"Horário local exato agora: {now.strftime('%H:%M:%S')} ({tz_label}), "
        f"{wd}, {now.strftime('%d/%m/%Y')}."
    )


def activate_mode(mode_query: str) -> str:
    q = mode_query.lower().strip()
    modes = load_modes()
    chosen: Optional[Dict[str, Any]] = None
    for m in modes:
        mid = str(m.get("id", "")).lower()
        mname = str(m.get("name", "")).lower()
        if q == mid or q == mname or (q and (q in mid or q in mname or mid in q)):
            chosen = m
            break
    if chosen is None:
        available = ", ".join(m.get("name", m.get("id", "")) for m in modes)
        return f"Modo '{mode_query}' não encontrado. Modos disponíveis: {available}."

    results: List[str] = []
    for app in chosen.get("apps", []):
        app_str = str(app).strip()
        if app_str:
            results.append(_open_app(app_str))
    yt_q = str(chosen.get("youtube_query", "")).strip()
    if yt_q:
        results.append(_play_youtube(yt_q))
    summary = " ".join(results) if results else "Nenhum app configurado neste modo."
    return f"{chosen.get('name', mode_query)} ativado! {summary}"


@ToolRegistry.register("windows_control")
class WindowsControlTool(BaseTool):
    """Control Windows apps, custom modes (e.g. Modo Foco), YouTube, Spotify, and media."""

    tool_id = "windows_control"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="windows_control",
            description=(
                "ALWAYS use this tool whenever the user asks to control Windows apps, windows, "
                "browser tabs, text, keys, scrolling, web search, YouTube, Spotify, or media: "
                "open apps (open_app), close apps gracefully (close_app), list real visible windows "
                "on screen (list_windows), download images/files into the real Windows Downloads folder "
                "(download_file), check recent downloads (list_downloads), control browser tabs/navigation "
                "without ever closing Jarvis HUD (browser_action), minimize/maximize/restore/snap/focus "
                "windows or show desktop (window_control), Google search visibly (search_web), "
                "type text with verified target focus (type_text), erase text or undo (erase_text), "
                "press keys/shortcuts (press_key), scroll up/down (scroll), activate workspace modes "
                "(activate_mode), play YouTube (play_youtube), play Spotify (spotify), open URLs (open_url), "
                "or control media/volume (media)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "open_app",
                            "close_app",
                            "list_windows",
                            "local_time",
                            "download_file",
                            "list_downloads",
                            "browser_action",
                            "window_control",
                            "search_web",
                            "activate_mode",
                            "play_youtube",
                            "spotify",
                            "media",
                            "open_url",
                            "type_text",
                            "erase_text",
                            "press_key",
                            "scroll",
                        ],
                        "description": "Action to perform on Windows.",
                    },
                    "target": {
                        "type": "string",
                        "description": (
                            "App name for 'open_app'/'close_app' (or 'active' for foreground window), "
                            "URL to download for 'download_file', "
                            "browser command for 'browser_action' ('close_tab', 'new_tab', 'reopen_tab', "
                            "'next_tab', 'prev_tab', 'refresh', 'back', 'forward', 'address_bar'), "
                            "window command for 'window_control' ('minimize', 'maximize', 'restore', "
                            "'snap_left', 'snap_right', 'focus', 'show_desktop'), Google search query for "
                            "'search_web', mode name ('foco', 'estudo', 'trabalho'), YouTube/Spotify query, "
                            "URL, media command ('play_pause', 'next', 'previous', 'volume_up', 'volume_down', 'mute'), "
                            "text for 'type_text', erase mode for 'erase_text' ('word', 'line', 'all', 'undo', or integer '5'), "
                            "key/combo for 'press_key' (e.g. 'enter', 'escape', 'ctrl+z', 'alt+tab', 'f5'), "
                            "or scroll direction for 'scroll' ('down', 'up', 'down 5', 'up 3')."
                        ),
                    },
                    "app": {
                        "type": "string",
                        "description": (
                            "Optional target app/window name to focus or control (used with 'type_text', "
                            "'erase_text', 'press_key', 'scroll', or 'window_control', e.g. 'bloco de notas', "
                            "'whatsapp', 'antigravity', 'chrome'). Omit to act on the active non-Jarvis window."
                        ),
                    },
                    "filename": {
                        "type": "string",
                        "description": "Optional filename when using action='download_file'.",
                    },
                    "press_enter": {
                        "type": "boolean",
                        "description": (
                            "Optional: set true to press Enter right after typing "
                            "(useful for sending messages or searching when action is 'type_text')."
                        ),
                    },
                },
                "required": ["action"],
            },
            category="system",
        )

    def execute(self, **params: Any) -> ToolResult:
        action = str(params.get("action", "")).strip().lower()
        target = str(params.get("target", "")).strip()
        app = str(params.get("app", "")).strip()
        filename = str(params.get("filename", "")).strip()
        press_enter = bool(params.get("press_enter", False))
        try:
            if action == "open_app":
                msg = _open_app(target)
            elif action == "close_app":
                msg = _close_app(target or "active")
            elif action == "list_windows":
                msg = _list_visible_windows()
            elif action == "local_time":
                msg = _local_time_info()
            elif action == "download_file":
                msg = _download_file(target, filename=filename)
            elif action == "list_downloads":
                msg = _list_downloads()
            elif action == "browser_action":
                msg = _browser_action(target)
            elif action == "window_control":
                msg = _window_control(target, app=app)
            elif action == "search_web":
                msg = _search_web(target)
            elif action == "activate_mode":
                msg = activate_mode(target)
            elif action == "play_youtube":
                msg = _play_youtube(target)
            elif action == "spotify":
                msg = _open_spotify(target)
            elif action == "media":
                msg = _media_control(target or "play_pause")
            elif action == "open_url":
                url = target if target.startswith(("http://", "https://")) else f"https://{target}"
                _open_visible(url)
                msg = f"Solicitei a abertura de {url} no navegador."
            elif action == "type_text":
                msg = _type_text(target, app=app, press_enter=press_enter)
            elif action == "erase_text":
                msg = _erase_text(target or "word", app=app)
            elif action == "press_key":
                msg = _press_key(target, app=app)
            elif action == "scroll":
                msg = _scroll_screen(target or "down", app=app)
            else:
                return ToolResult(
                    tool_name="windows_control",
                    content=f"Ação desconhecida: {action}",
                    success=False,
                )
            return ToolResult(tool_name="windows_control", content=msg, success=True)
        except Exception as exc:
            return ToolResult(
                tool_name="windows_control",
                content=f"Erro ao executar {action}: {exc}",
                success=False,
            )


__all__ = ["WindowsControlTool", "load_modes", "save_modes", "activate_mode"]
