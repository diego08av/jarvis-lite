"""OpenJarvis Double-Clap Background Sentinel & Multi-Monitor Stark Routine.

Listens quietly in the background for 2 claps even when OpenJarvis, Spotify,
and Antigravity are closed. On double clap:
- Starts the standalone J.A.R.V.I.S. 2.0 API + compiled HUD server (8010)
- Starts the native Windows Desktop Helper (Buddy Orb, diagrams, global hotkeys)
- Opens Spotify on the left 50% of the primary monitor & starts Liked Songs
- Opens Antigravity on the right 50% of the primary monitor
- Opens J.A.R.V.I.S. 2.0 standalone Chromium app window on the secondary monitor
  with ?autowelcome=1
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wintypes
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import psutil

try:
    import numpy as np
    import sounddevice as sd

    AUDIO_AVAILABLE = True
except ImportError:
    AUDIO_AVAILABLE = False

REPO_DIR = Path(__file__).resolve().parent
VENV_SCRIPTS = REPO_DIR / ".venv" / "Scripts"
HELPER_SCRIPT = REPO_DIR / "jarvis_desktop_helper.py"
LOG_DIR = Path.home() / ".openjarvis"
LOG_FILE = LOG_DIR / "sentinel.log"
API_LOG_FILE = LOG_DIR / "api.log"
HELPER_LOG_FILE = LOG_DIR / "helper.log"
APP_PROFILE_DIR = Path.home() / ".openjarvis" / "app-profile"

API_PORT = 8010
UI_PORT = 8010
API_HEALTH_URL = f"http://127.0.0.1:{API_PORT}/health"
UI_URL = f"http://127.0.0.1:{API_PORT}"

SW_MAXIMIZE = 3
SW_RESTORE = 9
SW_SHOWNORMAL = 1
GW_OWNER = 4
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
MUTEX_NAME = "OpenJarvisClapSentinelMutex"
ERROR_ALREADY_EXISTS = 183

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateMutexW.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL

VK_RETURN = 0x0D
VK_SPACE = 0x20
VK_MEDIA_PLAY_PAUSE = 0xB3
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002

_routine_lock = threading.Lock()
_mutex_handle = None


def _setup_logging() -> logging.Logger:
    log = logging.getLogger("openjarvis.sentinel")
    log.setLevel(logging.INFO)
    if not log.handlers:
        fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            fh = logging.FileHandler(LOG_FILE, encoding="utf-8")
            fh.setFormatter(fmt)
            log.addHandler(fh)
        except OSError:
            pass
        if sys.stdout is not None:
            sh = logging.StreamHandler(sys.stdout)
            sh.setFormatter(fmt)
            log.addHandler(sh)
        if not log.handlers:
            log.addHandler(logging.NullHandler())
    return log


logger = _setup_logging()


def enable_dpi_awareness() -> None:
    """Use Per-Monitor DPI Awareness so Win32 rects match physical pixels."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def get_monitors() -> Tuple[Tuple[int, int, int, int], Tuple[int, int, int, int]]:
    """Return ((px, py, pw, ph), (sx, sy, sw, sh)) using taskbar-safe rcWork."""
    user32 = ctypes.windll.user32
    monitors: List[Dict[str, object]] = []

    def _cb(h_mon, _hdc, _lprc, _data) -> int:
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if user32.GetMonitorInfoW(h_mon, ctypes.byref(mi)):
            r = mi.rcWork
            monitors.append(
                {
                    "primary": bool(mi.dwFlags & 1),
                    "rect": (
                        int(r.left),
                        int(r.top),
                        int(r.right - r.left),
                        int(r.bottom - r.top),
                    ),
                }
            )
        return 1

    proc_type = ctypes.WINFUNCTYPE(
        ctypes.c_int,
        wintypes.HMONITOR,
        wintypes.HDC,
        ctypes.POINTER(_RECT),
        wintypes.LPARAM,
    )
    user32.EnumDisplayMonitors(None, None, proc_type(_cb), 0)

    primary = next(
        (m["rect"] for m in monitors if m["primary"]),
        monitors[0]["rect"] if monitors else (0, 0, 1920, 1032),
    )
    secondary = next(
        (m["rect"] for m in monitors if not m["primary"]),
        primary,
    )
    return primary, secondary  # type: ignore[return-value]


def find_top_windows(
    *,
    process_names: Optional[Tuple[str, ...]] = None,
    title_contains: Optional[Tuple[str, ...]] = None,
) -> List[Tuple[int, str, str]]:
    """Return list of (hwnd, proc_name, window_title) for visible main windows."""
    user32 = ctypes.windll.user32
    proc_filter = tuple(p.lower() for p in (process_names or ()))
    title_filter = tuple(t.lower() for t in (title_contains or ()))

    pid_names: Dict[int, str] = {}
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            pid_names[proc.info["pid"]] = (proc.info["name"] or "").lower()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    matches: List[Tuple[int, str, str]] = []

    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        if user32.GetWindow(hwnd, GW_OWNER) != 0:
            return True

        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True

        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        pname = pid_names.get(pid.value, "")

        if proc_filter and pname not in proc_filter:
            return True
        if title_filter and not any(tok in title.lower() for tok in title_filter):
            return True

        rect = _RECT()
        if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            if (rect.right - rect.left) < 120 or (rect.bottom - rect.top) < 120:
                return True

        matches.append((hwnd, pname, title))
        return True

    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows(enum_proc(_enum_cb), 0)
    return matches


def snap_window(hwnd: int, x: int, y: int, w: int, h: int, *, maximize: bool = False) -> None:
    """Restore, move/resize, optionally maximize, and bring window to front."""
    user32 = ctypes.windll.user32
    user32.ShowWindow(hwnd, SW_RESTORE)
    time.sleep(0.08)
    user32.MoveWindow(hwnd, int(x), int(y), int(w), int(h), True)
    if maximize:
        time.sleep(0.08)
        user32.ShowWindow(hwnd, SW_MAXIMIZE)
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


def wait_and_snap(
    *,
    process_names: Optional[Tuple[str, ...]] = None,
    title_contains: Optional[Tuple[str, ...]] = None,
    x: int,
    y: int,
    w: int,
    h: int,
    maximize: bool = False,
    timeout: float = 18.0,
) -> Optional[Tuple[int, str, str]]:
    """Wait for a matching top-level window and snap it to the target rect."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        wins = find_top_windows(
            process_names=process_names, title_contains=title_contains
        )
        if wins:
            hwnd, pname, title = wins[0]
            snap_window(hwnd, x, y, w, h, maximize=maximize)
            return (hwnd, pname, title)
        time.sleep(0.4)
    return None


def _is_url_up(url: str, timeout: float = 1.5, *, require_200: bool = False) -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=timeout) as resp:
            if require_200:
                return resp.status == 200
            return 200 <= resp.status < 500
    except Exception:
        return False


def _is_api_healthy(timeout: float = 1.2) -> bool:
    return _is_url_up(API_HEALTH_URL, timeout=timeout, require_200=True)


def _shell_open(target: str) -> None:
    ret = ctypes.windll.shell32.ShellExecuteW(None, "open", target, None, None, SW_SHOWNORMAL)
    if ret <= 32:
        raise OSError(f"ShellExecuteW failed ({ret}) for {target}")


def _press_vk(vk_code: int, *, extended: bool = True) -> None:
    user32 = ctypes.windll.user32
    flags = KEYEVENTF_EXTENDEDKEY if extended else 0
    user32.keybd_event(vk_code, 0, flags, 0)
    time.sleep(0.05)
    user32.keybd_event(vk_code, 0, flags | KEYEVENTF_KEYUP, 0)


def _safe_is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _find_spotify_exe() -> Optional[Path]:
    candidates = [
        Path(os.environ.get("APPDATA", "")) / "Spotify" / "Spotify.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps" / "Spotify.exe",
    ]
    return next((p for p in candidates if _safe_is_file(p)), None)


def _find_antigravity_exe() -> Optional[Path]:
    candidates = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Antigravity" / "Antigravity.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "antigravity" / "Antigravity.exe",
        Path(r"C:\Program Files\Antigravity\Antigravity.exe"),
    ]
    return next((p for p in candidates if _safe_is_file(p)), None)


def _find_app_browser() -> Optional[Path]:
    pf_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    local_app_data = os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))
    candidates = [
        Path(pf_x86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(local_app_data) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(pf_x86) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(local_app_data) / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]
    for candidate in candidates:
        if _safe_is_file(candidate):
            return candidate
    for exe_name in ("msedge.exe", "chrome.exe"):
        found = shutil.which(exe_name)
        if found:
            path = Path(found)
            if _safe_is_file(path):
                return path
    return None


def _build_child_env() -> Dict[str, str]:
    env = os.environ.copy()
    scripts_str = str(VENV_SCRIPTS)
    existing_path = env.get("PATH", "")
    if scripts_str.lower() not in existing_path.lower():
        env["PATH"] = f"{scripts_str}{os.pathsep}{existing_path}" if existing_path else scripts_str
    return env


def _spawn_detached(
    cmd: List[str],
    *,
    env: Optional[Dict[str, str]] = None,
    log_path: Optional[Path] = None,
) -> subprocess.Popen:
    flags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    log_fh = None
    try:
        if log_path is not None:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_fh = log_path.open("ab")
    except OSError:
        log_fh = None

    try:
        return subprocess.Popen(
            cmd,
            cwd=str(REPO_DIR),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_fh if log_fh is not None else subprocess.DEVNULL,
            stderr=subprocess.STDOUT if log_fh is not None else subprocess.DEVNULL,
            creationflags=flags,
            close_fds=True,
        )
    finally:
        if log_fh is not None:
            try:
                log_fh.close()
            except OSError:
                pass


def _start_openjarvis_services() -> None:
    """Start standalone J.A.R.V.I.S. 2.0 API+HUD (8010) and Desktop Helper detached."""
    child_env = _build_child_env()
    if not _is_api_healthy(timeout=1.2):
        jarvis_exe = VENV_SCRIPTS / "jarvis.exe"
        if jarvis_exe.is_file():
            cmd = [str(jarvis_exe), "serve", "--host", "127.0.0.1", "--port", str(API_PORT)]
        else:
            py_exe = VENV_SCRIPTS / "python.exe"
            py_cmd = str(py_exe) if py_exe.is_file() else sys.executable
            cmd = [py_cmd, "-m", "openjarvis.cli", "serve", "--host", "127.0.0.1", "--port", str(API_PORT)]
        logger.info("Starting OpenJarvis 2.0 server on port %d...", API_PORT)
        _spawn_detached(cmd, env=child_env, log_path=API_LOG_FILE)

    deadline = time.monotonic() + 25.0
    api_ready = False
    while time.monotonic() < deadline:
        if _is_api_healthy(timeout=1.2):
            api_ready = True
            break
        time.sleep(0.35)

    if api_ready:
        logger.info("OpenJarvis 2.0 server healthy (HTTP 200) on port %d.", API_PORT)
    else:
        logger.warning("OpenJarvis 2.0 server did not return HTTP 200 within 25s.")

    if HELPER_SCRIPT.is_file():
        pythonw_exe = VENV_SCRIPTS / "pythonw.exe"
        if pythonw_exe.is_file():
            helper_py = str(pythonw_exe)
        elif (VENV_SCRIPTS / "python.exe").is_file():
            helper_py = str(VENV_SCRIPTS / "python.exe")
        else:
            helper_py = sys.executable
        helper_cmd = [helper_py, str(HELPER_SCRIPT), "--replace"]
        logger.info("Starting OpenJarvis Desktop Helper (--replace)...")
        _spawn_detached(helper_cmd, env=child_env, log_path=HELPER_LOG_FILE)
    else:
        logger.warning("Desktop helper script not found: %s", HELPER_SCRIPT)


def _is_spotify_paused(title: str) -> bool:
    low = title.strip().lower()
    return low in ("spotify", "spotify free", "spotify premium", "")


def _launch_and_play_spotify(x: int, y: int, w: int, h: int) -> None:
    logger.info("Launching Spotify Liked Songs on (%d, %d, %d, %d)...", x, y, w, h)
    try:
        _shell_open("spotify:collection:tracks")
    except OSError:
        exe = _find_spotify_exe()
        if exe:
            subprocess.Popen([str(exe)])
            time.sleep(2.5)
            try:
                _shell_open("spotify:collection:tracks")
            except OSError:
                pass

    win = wait_and_snap(process_names=("spotify.exe",), x=x, y=y, w=w, h=h, timeout=18.0)
    time.sleep(2.5)
    wins = find_top_windows(process_names=("spotify.exe",))
    if wins:
        hwnd, _, title = wins[0]
        snap_window(hwnd, x, y, w, h)
        if _is_spotify_paused(title):
            _press_vk(VK_MEDIA_PLAY_PAUSE, extended=True)
            time.sleep(0.9)
            wins_after = find_top_windows(process_names=("spotify.exe",))
            if wins_after and _is_spotify_paused(wins_after[0][2]):
                try:
                    _shell_open("spotify:collection:tracks")
                except OSError:
                    pass
                time.sleep(0.9)
                snap_window(wins_after[0][0], x, y, w, h)
                _press_vk(VK_RETURN, extended=False)
                time.sleep(0.4)
                _press_vk(VK_MEDIA_PLAY_PAUSE, extended=True)
                time.sleep(0.4)
                if find_top_windows(process_names=("spotify.exe",)) and _is_spotify_paused(
                    find_top_windows(process_names=("spotify.exe",))[0][2]
                ):
                    _press_vk(VK_SPACE, extended=False)
        logger.info("Spotify active: %s", title)
    elif win is None:
        logger.warning("Spotify window not detected within timeout.")


def _launch_antigravity(x: int, y: int, w: int, h: int) -> None:
    logger.info("Positioning Antigravity on (%d, %d, %d, %d)...", x, y, w, h)
    existing = find_top_windows(process_names=("antigravity.exe",))
    if not existing:
        exe = _find_antigravity_exe()
        if exe:
            _shell_open(str(exe))
        else:
            logger.warning("Antigravity executable not found.")
            return
    win = wait_and_snap(process_names=("antigravity.exe",), x=x, y=y, w=w, h=h, timeout=20.0)
    if win:
        logger.info("Antigravity snapped: %s", win[2])


def _launch_jarvis_secondary(x: int, y: int, w: int, h: int) -> None:
    deadline = time.monotonic() + 25.0
    while time.monotonic() < deadline:
        if _is_api_healthy(timeout=1.0):
            break
        time.sleep(0.35)

    profile_dir = APP_PROFILE_DIR
    profile_dir.mkdir(parents=True, exist_ok=True)
    target_url = f"http://127.0.0.1:{API_PORT}/?autowelcome=1"
    browser = _find_app_browser()
    logger.info(
        "Launching J.A.R.V.I.S. 2.0 standalone HUD (%s) on secondary monitor (%d, %d, %d, %d)...",
        target_url,
        x,
        y,
        w,
        h,
    )
    if browser:
        subprocess.Popen(
            [
                str(browser),
                f"--app={target_url}",
                f"--user-data-dir={profile_dir}",
                "--autoplay-policy=no-user-gesture-required",
                "--no-first-run",
                "--no-default-browser-check",
                f"--window-position={x},{y}",
                f"--window-size={w},{h}",
            ],
            cwd=str(REPO_DIR),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )
    else:
        _shell_open(target_url)

    browser_procs = (browser.name.lower(),) if browser else None
    win = wait_and_snap(
        process_names=browser_procs,
        title_contains=("openjarvis", "j.a.r.v.i.s."),
        x=x,
        y=y,
        w=w,
        h=h,
        maximize=True,
        timeout=18.0,
    )
    if win:
        logger.info("OpenJarvis HUD snapped on secondary monitor: %s", win[2])


def run_stark_routine(*, dry_run: bool = False) -> None:
    enable_dpi_awareness()
    primary, secondary = get_monitors()
    px, py, pw, ph = primary
    sx, sy, sw, sh = secondary

    spotify_rect = (px, py, pw // 2, ph)
    antigravity_rect = (px + pw // 2, py, pw - pw // 2, ph)
    jarvis_rect = (sx, sy, sw, sh)

    spotify_exe = _find_spotify_exe()
    antigravity_exe = _find_antigravity_exe()
    browser_exe = _find_app_browser()
    jarvis_exe = VENV_SCRIPTS / "jarvis.exe"
    pythonw_exe = VENV_SCRIPTS / "pythonw.exe"
    mic_id, mic_name = _pick_best_mic()

    if dry_run:
        print(f"PRIMARY_WORK_AREA: {primary}")
        print(f"SECONDARY_WORK_AREA: {secondary}")
        print(f"SPOTIFY_RECT (LEFT 50%): {spotify_rect}")
        print(f"ANTIGRAVITY_RECT (RIGHT 50%): {antigravity_rect}")
        print(f"JARVIS_RECT (SECONDARY): {jarvis_rect}")
        print(f"API_PORT: {API_PORT} | UI_PORT: {UI_PORT}")
        print(f"API_HEALTH_URL: {API_HEALTH_URL}")
        print(f"UI_URL: {UI_URL}")
        print(f"APP_URL: http://127.0.0.1:{API_PORT}/?autowelcome=1")
        print(f"APP_PROFILE_DIR: {APP_PROFILE_DIR}")
        print(f"JARVIS_EXE: {jarvis_exe} (exists={jarvis_exe.is_file()})")
        print(f"PYTHONW_EXE: {pythonw_exe} (exists={pythonw_exe.is_file()})")
        print(f"HELPER_SCRIPT: {HELPER_SCRIPT} (exists={HELPER_SCRIPT.is_file()})")
        print(f"SPOTIFY_EXE: {spotify_exe}")
        print(f"ANTIGRAVITY_EXE: {antigravity_exe}")
        print(f"BROWSER_EXE: {browser_exe}")
        print(f"MIC_SELECTED: id={mic_id}, name={mic_name}")
        print(f"API_UP: {_is_api_healthy()} | UI_UP: {_is_url_up(UI_URL)}")
        return

    if not _routine_lock.acquire(blocking=False):
        logger.info("Routine already running; skipping duplicate trigger.")
        return

    try:
        logger.info("=== STARK ROUTINE TRIGGERED ===")
        _start_openjarvis_services()
        t_spotify = threading.Thread(target=_launch_and_play_spotify, args=spotify_rect, daemon=True)
        t_anti = threading.Thread(target=_launch_antigravity, args=antigravity_rect, daemon=True)
        t_jarvis = threading.Thread(target=_launch_jarvis_secondary, args=jarvis_rect, daemon=True)
        t_spotify.start()
        t_anti.start()
        t_jarvis.start()
        t_spotify.join(timeout=26.0)
        t_anti.join(timeout=26.0)
        t_jarvis.join(timeout=32.0)
        logger.info("=== STARK ROUTINE COMPLETED ===")
    finally:
        _routine_lock.release()


def _pick_best_mic() -> Tuple[Optional[int], str]:
    if not AUDIO_AVAILABLE:
        return None, "unavailable"
    try:
        all_devs = sd.query_devices()
        hostapis = sd.query_hostapis()
        default_in = sd.default.device[0]
        virtual = ("droidcam", "iriun", "vb-cable", "voicemeeter", "virtual")
        if default_in is not None and default_in >= 0:
            def_name = str(all_devs[default_in].get("name", ""))
            if not any(k in def_name.lower() for k in virtual):
                return int(default_in), def_name

        # Prefer physical MME/WASAPI microphone (Realtek first)
        candidates: List[Tuple[int, str]] = []
        for idx, dev in enumerate(all_devs):
            if dev.get("max_input_channels", 0) <= 0:
                continue
            api_name = (
                hostapis[dev["hostapi"]]["name"]
                if dev["hostapi"] < len(hostapis)
                else ""
            )
            if "MME" not in api_name and "WASAPI" not in api_name:
                continue
            name = str(dev.get("name", ""))
            low = name.lower()
            if any(skip in low for skip in ("mapeador", "mixagem", "stereo mix", "alto-falante")):
                continue
            if any(v in low for v in virtual):
                continue
            candidates.append((idx, name))

        for idx, name in candidates:
            if "realtek" in name.lower():
                return idx, name
        if candidates:
            return candidates[0]
    except Exception as exc:
        logger.warning("Failed to pick mic: %s", exc)
    return None, "default"


class SentinelClapListener:
    def __init__(self, threshold: float = 0.24, min_gap: float = 0.14, max_gap: float = 0.90, cooldown: float = 8.0):
        self.threshold = threshold
        self.min_gap = min_gap
        self.max_gap = max_gap
        self.cooldown = cooldown
        self._last_clap_time = 0.0
        self._last_peak_time = 0.0
        self._last_activation_time = 0.0
        self._ambient_rms = 0.008
        self._stream = None

    def _on_double_clap(self) -> None:
        api_up = _is_api_healthy(timeout=0.8)
        ui_up = _is_url_up(UI_URL, timeout=0.8)
        if api_up and ui_up:
            logger.info("Double clap ignored by sentinel because OpenJarvis is already running.")
            return
        logger.info("Double clap detected while closed! Launching Stark routine...")
        threading.Thread(target=run_stark_routine, daemon=True).start()

    def _callback(self, indata, _frames, _time_info, _status) -> None:
        samples = indata[:, 0]
        peak = float(np.max(np.abs(samples)))
        rms = float(np.sqrt(np.mean(samples * samples)))

        if peak < self.threshold * 0.7:
            self._ambient_rms = self._ambient_rms * 0.96 + rms * 0.04

        now = time.monotonic()
        if now - self._last_activation_time < self.cooldown:
            return
        if now - self._last_peak_time < 0.11:
            return

        crest = peak / (rms + 1e-6)
        if not (peak >= self.threshold and rms > self._ambient_rms * 2.4 and crest >= 2.2):
            return

        self._last_peak_time = now
        gap = now - self._last_clap_time
        if self.min_gap <= gap <= self.max_gap:
            self._last_clap_time = 0.0
            self._last_activation_time = now
            threading.Thread(target=self._on_double_clap, daemon=True).start()
        else:
            self._last_clap_time = now

    def run_forever(self) -> None:
        if not AUDIO_AVAILABLE:
            logger.error("sounddevice/numpy unavailable; cannot run clap sentinel.")
            return
        mic_id, mic_name = _pick_best_mic()
        dev_info = sd.query_devices(mic_id) if mic_id is not None else sd.query_devices(kind="input")
        samplerate = int(dev_info.get("default_samplerate", 16000) or 16000)
        blocksize = max(256, int(samplerate * 0.032))
        logger.info("Sentinel listening for 2 claps on mic [%s] %s (%d Hz)", mic_id, mic_name, samplerate)
        self._stream = sd.InputStream(
            device=mic_id,
            channels=1,
            samplerate=samplerate,
            blocksize=blocksize,
            callback=self._callback,
        )
        self._stream.start()
        try:
            while True:
                time.sleep(1.0)
        except KeyboardInterrupt:
            pass
        finally:
            if self._stream is not None:
                self._stream.stop()
                self._stream.close()


def _terminate_existing_sentinels(timeout: float = 2.0) -> int:
    """Terminate other running jarvis_sentinel.py Python processes safely."""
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

    targets: List[psutil.Process] = []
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
            if "jarvis_sentinel.py" in joined:
                targets.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
        except Exception:
            continue

    if not targets:
        return 0

    logger.info("Replacing %d existing jarvis_sentinel.py process(es)...", len(targets))
    for proc in targets:
        try:
            proc.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    try:
        _gone, alive = psutil.wait_procs(targets, timeout=max(0.2, float(timeout)))
    except Exception:
        alive = targets

    for proc in alive:
        try:
            proc.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    if alive:
        try:
            psutil.wait_procs(alive, timeout=0.6)
        except Exception:
            pass

    return len(targets)


def _acquire_single_instance_mutex() -> bool:
    global _mutex_handle
    handle = _kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        return False
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        _kernel32.CloseHandle(handle)
        return False
    _mutex_handle = handle
    return True


def _release_single_instance_mutex() -> None:
    global _mutex_handle
    if _mutex_handle:
        try:
            _kernel32.CloseHandle(_mutex_handle)
        except Exception:
            pass
        _mutex_handle = None


def main() -> None:
    parser = argparse.ArgumentParser(description="OpenJarvis Background 2-Clap Sentinel")
    parser.add_argument("--dry-run", action="store_true", help="Print monitor layout and paths without launching")
    parser.add_argument("--run-now", action="store_true", help="Execute Stark multi-monitor routine immediately")
    parser.add_argument(
        "--replace",
        action="store_true",
        help="Terminate any stale jarvis_sentinel.py processes before starting",
    )
    args = parser.parse_args()

    if args.dry_run:
        run_stark_routine(dry_run=True)
        return
    if args.run_now:
        run_stark_routine(dry_run=False)
        return

    if args.replace:
        _terminate_existing_sentinels(timeout=2.0)

    acquired = _acquire_single_instance_mutex()
    if not acquired and args.replace:
        for _ in range(15):
            time.sleep(0.1)
            acquired = _acquire_single_instance_mutex()
            if acquired:
                break
    if not acquired:
        logger.info("Sentinel already running (mutex exists); exiting.")
        return

    try:
        enable_dpi_awareness()
        SentinelClapListener().run_forever()
    finally:
        _release_single_instance_mutex()


if __name__ == "__main__":
    main()
