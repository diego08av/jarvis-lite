"""Standalone Windows desktop app launcher for J.A.R.V.I.S. 2.0 (OpenJarvis).

Designed to run silently via `.venv\\Scripts\\pythonw.exe` with zero terminal windows:
- Single-instance Win32 mutex guard (`OpenJarvisDesktopAppLauncherMutex`) that
  restores and focuses the running app window if already open.
- Cleans up stale port 8010 / 5173 listeners and stale `jarvis_desktop_helper.py`
  processes before startup.
- Starts the OpenJarvis API server (`127.0.0.1:8010`), waits for `/health` == 200,
  starts the floating desktop helper (`jarvis_desktop_helper.py --replace`), and
  opens a standalone Chromium app window (`msedge.exe` / `chrome.exe`) using a
  dedicated `~/.openjarvis/app-profile` directory.
- Monitors both the launched browser process and every process referencing
  `app-profile`; when the app window closes, immediately tears down the desktop
  helper (removing the floating orb/overlays) and the API server tree.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import ctypes.wintypes as wintypes
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import IO, Any, Optional

import psutil

# ---------------------------------------------------------------------------
# Paths & Constants
# ---------------------------------------------------------------------------

REPO_DIR = Path(__file__).resolve().parent
VENV_SCRIPTS = REPO_DIR / ".venv" / "Scripts"
PYTHONW_EXE = VENV_SCRIPTS / "pythonw.exe"
PYTHON_EXE = VENV_SCRIPTS / "python.exe"
JARVIS_EXE = VENV_SCRIPTS / "jarvis.exe"
HELPER_SCRIPT = REPO_DIR / "jarvis_desktop_helper.py"
ICON_PATH = REPO_DIR / "jarvis_icon.ico"
STATIC_INDEX_PATH = REPO_DIR / "src" / "openjarvis" / "server" / "static" / "index.html"

APP_DATA_DIR = Path.home() / ".openjarvis"
PROFILE_DIR = APP_DATA_DIR / "app-profile"
LAUNCHER_LOG_PATH = APP_DATA_DIR / "launcher.log"
API_LOG_PATH = APP_DATA_DIR / "api.log"
HELPER_LOG_PATH = APP_DATA_DIR / "helper.log"

API_HOST = "127.0.0.1"
API_PORT = 8010
STALE_PORTS = frozenset({8010, 5173})
API_BASE_URL = f"http://{API_HOST}:{API_PORT}"
API_HEALTH_URL = f"{API_BASE_URL}/health"

HEALTH_TIMEOUT_SECONDS = 30.0
HEALTH_POLL_INTERVAL_SECONDS = 0.25
STARTUP_GRACE_SECONDS = 2.0
CLOSE_POLL_INTERVAL_SECONDS = 0.35
TERMINATE_TIMEOUT_SECONDS = 2.0

MUTEX_NAME = "OpenJarvisDesktopAppLauncherMutex"
ERROR_ALREADY_EXISTS = 183
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

SW_SHOW = 5
SW_RESTORE = 9
MB_OK = 0x00000000
MB_ICONERROR = 0x00000010

SHORTCUT_FILENAME = "J.A.R.V.I.S..lnk"
SHORTCUT_DESCRIPTION = "J.A.R.V.I.S. 2.0 \u2014 Assistente Neural"

# ---------------------------------------------------------------------------
# Win32 API bindings
# ---------------------------------------------------------------------------

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32 = ctypes.WinDLL("user32", use_last_error=True)

_kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
_kernel32.CreateMutexW.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL
_kernel32.GetCurrentThreadId.argtypes = []
_kernel32.GetCurrentThreadId.restype = wintypes.DWORD

_WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

_user32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
_user32.EnumWindows.restype = wintypes.BOOL
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.IsWindowVisible.restype = wintypes.BOOL
_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.IsIconic.restype = wintypes.BOOL
_user32.IsZoomed.argtypes = [wintypes.HWND]
_user32.IsZoomed.restype = wintypes.BOOL
_user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
_user32.GetWindowTextLengthW.restype = ctypes.c_int
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowTextW.restype = ctypes.c_int
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD
_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.ShowWindow.restype = wintypes.BOOL
_user32.BringWindowToTop.argtypes = [wintypes.HWND]
_user32.BringWindowToTop.restype = wintypes.BOOL
_user32.SetForegroundWindow.argtypes = [wintypes.HWND]
_user32.SetForegroundWindow.restype = wintypes.BOOL
_user32.GetForegroundWindow.argtypes = []
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
_user32.AttachThreadInput.restype = wintypes.BOOL
_user32.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
_user32.MessageBoxW.restype = ctypes.c_int


# ---------------------------------------------------------------------------
# Logging & GUI alert helpers
# ---------------------------------------------------------------------------

def _log(message: str) -> None:
    """Append a timestamped diagnostic line to `~/.openjarvis/launcher.log`."""
    try:
        APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        with LAUNCHER_LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(f"[{ts}] {message}\n")
    except OSError:
        pass


def _show_error_box(message: str, title: str = "J.A.R.V.I.S. 2.0") -> None:
    """Display a native Win32 error dialog without spawning a console."""
    try:
        _user32.MessageBoxW(None, message, title, MB_OK | MB_ICONERROR)
    except Exception:
        pass


def _open_child_log(path: Path) -> int | IO[bytes]:
    """Open a binary log file for child stdout/stderr, falling back to DEVNULL."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        return path.open("wb")
    except OSError:
        return subprocess.DEVNULL


# ---------------------------------------------------------------------------
# Path & Process Discovery Helpers
# ---------------------------------------------------------------------------

def _normalize_path_for_match(path_str: str) -> str:
    cleaned = path_str.strip().strip('"').strip("'")
    return os.path.normcase(os.path.normpath(cleaned)).replace("/", "\\")


def _cmdline_matches_profile(cmdline: list[str], profile_dir: Path) -> bool:
    if not cmdline:
        return False
    target = _normalize_path_for_match(str(profile_dir.resolve()))
    target_fwd = target.replace("\\", "/")
    for arg in cmdline:
        if not arg:
            continue
        arg_low = arg.lower()
        arg_back = arg_low.replace("/", "\\")
        if target in arg_back or target_fwd in arg_low:
            return True
    joined_back = " ".join(cmdline).lower().replace("/", "\\")
    return target in joined_back


def find_profile_processes(profile_dir: Path) -> list[psutil.Process]:
    """Return all running processes whose command line references `profile_dir`."""
    my_pid = os.getpid()
    matches: list[psutil.Process] = []
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            pid = proc.info.get("pid")
            if not pid or pid == my_pid:
                continue
            cmdline = proc.info.get("cmdline") or []
            if _cmdline_matches_profile(cmdline, profile_dir):
                matches.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return matches


def find_helper_processes() -> list[psutil.Process]:
    """Return all running `python*` processes executing `jarvis_desktop_helper.py`."""
    my_pid = os.getpid()
    matches: list[psutil.Process] = []
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            pid = proc.info.get("pid")
            if not pid or pid == my_pid:
                continue
            name = (proc.info.get("name") or "").lower()
            if not name.startswith("python"):
                continue
            cmdline = proc.info.get("cmdline") or []
            if any("jarvis_desktop_helper.py" in (arg or "").lower() for arg in cmdline):
                matches.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return matches


def find_listening_processes(ports: frozenset[int]) -> list[psutil.Process]:
    """Return processes currently listening on any TCP port in `ports`."""
    my_pid = os.getpid()
    pids: set[int] = set()

    try:
        conns = psutil.net_connections(kind="inet")
        for conn in conns:
            if (
                conn.status == psutil.CONN_LISTEN
                and conn.laddr
                and conn.laddr.port in ports
                and conn.pid
                and conn.pid not in (0, my_pid)
            ):
                pids.add(conn.pid)
    except (psutil.AccessDenied, OSError):
        for proc in psutil.process_iter(["pid"]):
            try:
                pid = proc.info.get("pid")
                if not pid or pid == my_pid:
                    continue
                for conn in proc.net_connections(kind="inet"):
                    if (
                        conn.status == psutil.CONN_LISTEN
                        and conn.laddr
                        and conn.laddr.port in ports
                    ):
                        pids.add(pid)
                        break
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue

    result: list[psutil.Process] = []
    for pid in pids:
        try:
            result.append(psutil.Process(pid))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return result


def collect_process_tree(popen_proc: Optional[subprocess.Popen[Any]]) -> list[psutil.Process]:
    """Return the root `psutil.Process` and all recursive children for a `Popen`."""
    if popen_proc is None:
        return []
    try:
        root = psutil.Process(popen_proc.pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return []

    procs: list[psutil.Process] = []
    try:
        procs.extend(root.children(recursive=True))
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        pass
    procs.append(root)
    return procs


def terminate_and_wait(procs: list[psutil.Process], timeout: float = TERMINATE_TIMEOUT_SECONDS) -> None:
    """Gracefully terminate `procs`, then force-kill any survivors after `timeout`."""
    my_pid = os.getpid()
    unique: dict[int, psutil.Process] = {}
    for proc in procs:
        try:
            if proc.pid and proc.pid not in (0, 4, my_pid):
                unique[proc.pid] = proc
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue

    targets = list(unique.values())
    if not targets:
        return

    for proc in targets:
        try:
            proc.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    _, alive = psutil.wait_procs(targets, timeout=timeout)
    for proc in alive:
        try:
            proc.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    if alive:
        psutil.wait_procs(alive, timeout=1.0)


def find_chromium_browser() -> Optional[Path]:
    """Locate an installed Chromium-based app browser (`msedge.exe` or `chrome.exe`)."""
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
        if candidate.is_file():
            return candidate

    for exe_name in ("msedge.exe", "chrome.exe"):
        found = shutil.which(exe_name)
        if found:
            path = Path(found)
            if path.is_file():
                return path
    return None


# ---------------------------------------------------------------------------
# Single-Instance Window Focus
# ---------------------------------------------------------------------------

def _get_window_title(hwnd: int) -> str:
    length = _user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    _user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _restore_and_focus_window(hwnd: int) -> None:
    if _user32.IsIconic(hwnd) or not _user32.IsZoomed(hwnd):
        _user32.ShowWindow(hwnd, SW_RESTORE)
    else:
        _user32.ShowWindow(hwnd, SW_SHOW)

    fg_hwnd = _user32.GetForegroundWindow()
    fg_tid = _user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
    cur_tid = _kernel32.GetCurrentThreadId()
    attached = False
    try:
        if fg_tid and fg_tid != cur_tid:
            attached = bool(_user32.AttachThreadInput(cur_tid, fg_tid, True))
        _user32.BringWindowToTop(hwnd)
        _user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            _user32.AttachThreadInput(cur_tid, fg_tid, False)


def focus_existing_app_window(profile_dir: Path) -> bool:
    """Find the visible OpenJarvis / J.A.R.V.I.S. app window and bring it to front."""
    profile_pids = {p.pid for p in find_profile_processes(profile_dir)}
    profile_matches: list[int] = []
    title_matches: list[int] = []

    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        if not _user32.IsWindowVisible(hwnd):
            return True
        title = _get_window_title(hwnd)
        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in profile_pids and title:
            profile_matches.append(hwnd)
            return True
        title_low = title.lower()
        if "openjarvis" in title_low or "j.a.r.v.i.s." in title_low:
            title_matches.append(hwnd)
        return True

    callback = _WNDENUMPROC(_enum_cb)
    _user32.EnumWindows(callback, 0)

    target_hwnd = (
        profile_matches[0]
        if profile_matches
        else (title_matches[0] if title_matches else None)
    )
    if target_hwnd is None:
        return False

    _restore_and_focus_window(target_hwnd)
    return True


# ---------------------------------------------------------------------------
# API Health & Process Lifecycle
# ---------------------------------------------------------------------------

def _build_child_env() -> dict[str, str]:
    env = os.environ.copy()
    scripts_str = str(VENV_SCRIPTS)
    existing_path = env.get("PATH", "")
    if scripts_str.lower() not in existing_path.lower():
        env["PATH"] = f"{scripts_str}{os.pathsep}{existing_path}" if existing_path else scripts_str
    return env


def _wait_for_api_health(
    api_proc: subprocess.Popen[Any],
    timeout: float = HEALTH_TIMEOUT_SECONDS,
) -> tuple[bool, str]:
    """Poll `http://127.0.0.1:8010/health` until HTTP 200, process exit, or timeout."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + timeout
    last_err = "timeout"

    while time.monotonic() < deadline:
        exit_code = api_proc.poll()
        if exit_code is not None:
            return False, f"API server exited prematurely with code {exit_code}."
        try:
            with opener.open(API_HEALTH_URL, timeout=1.5) as resp:
                if resp.status == 200:
                    return True, "ok"
                last_err = f"HTTP {resp.status}"
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            last_err = str(exc)
        time.sleep(HEALTH_POLL_INTERVAL_SECONDS)

    return False, f"API health check timed out after {int(timeout)}s ({last_err})."


def cleanup_stale_processes() -> None:
    """Stop stale port 8010/5173 listeners and stale desktop helper processes."""
    stale_targets: list[psutil.Process] = []
    stale_targets.extend(find_listening_processes(STALE_PORTS))
    stale_targets.extend(find_helper_processes())
    if stale_targets:
        _log(f"Stopping {len(stale_targets)} stale process(es) before launch.")
        terminate_and_wait(stale_targets, timeout=TERMINATE_TIMEOUT_SECONDS)


def run_app() -> int:
    """Main standalone desktop app lifecycle."""
    mutex_handle = _kernel32.CreateMutexW(None, False, MUTEX_NAME)
    last_err = ctypes.get_last_error()
    if not mutex_handle:
        _show_error_box("Failed to initialize single-instance lock for J.A.R.V.I.S.")
        return 1

    if last_err == ERROR_ALREADY_EXISTS:
        focus_existing_app_window(PROFILE_DIR)
        _kernel32.CloseHandle(mutex_handle)
        return 0

    api_proc: Optional[subprocess.Popen[Any]] = None
    helper_proc: Optional[subprocess.Popen[Any]] = None
    open_logs: list[IO[bytes]] = []
    shutdown_done = False
    stop_requested = False

    def _handle_signal(_signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True

    for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _handle_signal)
            except (ValueError, OSError):
                pass

    def shutdown_all() -> None:
        nonlocal shutdown_done, mutex_handle
        if shutdown_done:
            return
        shutdown_done = True
        _log("Shutting down desktop helper and API server...")

        # 1. Stop desktop helper (removes floating orb & overlays immediately)
        helper_targets = collect_process_tree(helper_proc)
        helper_targets.extend(find_helper_processes())
        terminate_and_wait(helper_targets, timeout=TERMINATE_TIMEOUT_SECONDS)

        # 2. Stop OpenJarvis API server tree and any listener left on port 8010
        api_targets = collect_process_tree(api_proc)
        api_targets.extend(find_listening_processes(frozenset({API_PORT})))
        terminate_and_wait(api_targets, timeout=TERMINATE_TIMEOUT_SECONDS)

        # 3. Close redirected log streams
        for fh in open_logs:
            try:
                fh.close()
            except OSError:
                pass
        open_logs.clear()

        # 4. Release mutex handle cleanly
        if mutex_handle:
            _kernel32.CloseHandle(mutex_handle)
            mutex_handle = None
        _log("Shutdown complete.")

    try:
        _log("Starting J.A.R.V.I.S. 2.0 desktop app...")

        browser_exe = find_chromium_browser()
        if browser_exe is None:
            msg = (
                "No compatible Chromium browser (Microsoft Edge or Google Chrome) "
                "was found on this machine."
            )
            _log(msg)
            shutdown_all()
            _show_error_box(msg)
            return 1

        cleanup_stale_processes()
        child_env = _build_child_env()

        # Start OpenJarvis API server
        if JARVIS_EXE.is_file():
            api_cmd = [str(JARVIS_EXE), "serve", "--host", API_HOST, "--port", str(API_PORT)]
        else:
            py_cmd = str(PYTHON_EXE) if PYTHON_EXE.is_file() else sys.executable
            api_cmd = [
                py_cmd,
                "-m",
                "openjarvis.cli",
                "serve",
                "--host",
                API_HOST,
                "--port",
                str(API_PORT),
            ]

        api_log = _open_child_log(API_LOG_PATH)
        if not isinstance(api_log, int):
            open_logs.append(api_log)

        _log(f"Launching API: {api_cmd}")
        api_proc = subprocess.Popen(
            api_cmd,
            cwd=str(REPO_DIR),
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=api_log,
            stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW,
        )

        healthy, health_reason = _wait_for_api_health(api_proc, timeout=HEALTH_TIMEOUT_SECONDS)
        if not healthy:
            msg = (
                "Could not start the J.A.R.V.I.S. local API server.\n\n"
                f"Details: {health_reason}\n"
                f"Log: {API_LOG_PATH}"
            )
            _log(msg)
            shutdown_all()
            _show_error_box(msg)
            return 1

        # Start native Desktop Helper (floating orb + HUD overlay + hotkeys)
        helper_python = str(PYTHONW_EXE) if PYTHONW_EXE.is_file() else sys.executable
        helper_cmd = [helper_python, str(HELPER_SCRIPT), "--replace"]
        helper_log = _open_child_log(HELPER_LOG_PATH)
        if not isinstance(helper_log, int):
            open_logs.append(helper_log)

        _log(f"Launching Desktop Helper: {helper_cmd}")
        helper_proc = subprocess.Popen(
            helper_cmd,
            cwd=str(REPO_DIR),
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=helper_log,
            stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW,
        )

        # Prepare dedicated Chromium app profile and launch standalone app window
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        browser_cmd = [
            str(browser_exe),
            f"--app={API_BASE_URL}",
            f"--user-data-dir={PROFILE_DIR}",
            "--window-size=1180,760",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-features=TranslateUI",
        ]
        _log(f"Launching App Window: {browser_cmd}")
        browser_proc = subprocess.Popen(
            browser_cmd,
            cwd=str(REPO_DIR),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )

        # Monitor until browser process exits AND zero `app-profile` processes remain
        launch_time = time.monotonic()
        while not stop_requested:
            elapsed = time.monotonic() - launch_time
            if elapsed >= STARTUP_GRACE_SECONDS and browser_proc.poll() is not None:
                if not find_profile_processes(PROFILE_DIR):
                    _log("App window and all app-profile processes exited.")
                    break
            time.sleep(CLOSE_POLL_INTERVAL_SECONDS)

        return 0
    except Exception as exc:
        _log(f"Unhandled launcher error: {exc!r}")
        shutdown_all()
        _show_error_box(f"J.A.R.V.I.S. launcher error:\n\n{exc}")
        return 1
    finally:
        shutdown_all()


# ---------------------------------------------------------------------------
# CLI Modes: --test-only and --install-shortcuts
# ---------------------------------------------------------------------------

def _is_valid_ico(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        return path.read_bytes()[:4] == b"\x00\x00\x01\x00"
    except OSError:
        return False


def run_test_only() -> int:
    """Verify required binaries/assets and print JSON without launching anything."""
    browser = find_chromium_browser()
    result = {
        "browser_exe": str(browser) if browser else None,
        "static_index_exists": STATIC_INDEX_PATH.is_file(),
        "icon_exists": _is_valid_ico(ICON_PATH),
        "helper_exists": HELPER_SCRIPT.is_file(),
        "jarvis_exe_exists": JARVIS_EXE.is_file(),
    }
    print(json.dumps(result, indent=2))
    return 0


def _ps_single_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def install_shortcuts() -> int:
    """Create `J.A.R.V.I.S..lnk` on the user's Desktop and Start Menu Programs."""
    launcher_script = Path(__file__).resolve()
    target_path = str(PYTHONW_EXE)
    arguments = f'"{launcher_script}"'
    working_dir = str(REPO_DIR)
    icon_location = str(ICON_PATH)

    ps_script = f"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$shell = New-Object -ComObject WScript.Shell
$desktopDir = [Environment]::GetFolderPath('Desktop')
$programsDir = [Environment]::GetFolderPath('Programs')
$desktopLnk = Join-Path $desktopDir {_ps_single_quote(SHORTCUT_FILENAME)}
$programsLnk = Join-Path $programsDir {_ps_single_quote(SHORTCUT_FILENAME)}

foreach ($lnkPath in @($desktopLnk, $programsLnk)) {{
    $sc = $shell.CreateShortcut($lnkPath)
    $sc.TargetPath = {_ps_single_quote(target_path)}
    $sc.Arguments = {_ps_single_quote(arguments)}
    $sc.WorkingDirectory = {_ps_single_quote(working_dir)}
    $sc.IconLocation = {_ps_single_quote(icon_location)}
    $sc.Description = "J.A.R.V.I.S. 2.0 $([char]0x2014) Assistente Neural"
    $sc.Save()
}}

[PSCustomObject]@{{
    desktop_shortcut = $desktopLnk
    start_menu_shortcut = $programsLnk
    desktop_exists = (Test-Path -LiteralPath $desktopLnk)
    start_menu_exists = (Test-Path -LiteralPath $programsLnk)
}} | ConvertTo-Json -Compress
""".strip()

    encoded = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
    proc = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-WindowStyle",
            "Hidden",
            "-EncodedCommand",
            encoded,
        ],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        creationflags=CREATE_NO_WINDOW,
        check=False,
    )
    if proc.returncode != 0:
        err_msg = (proc.stderr or proc.stdout or "").strip()
        if sys.stderr:
            print(f"Failed to install shortcuts: {err_msg}", file=sys.stderr)
        return proc.returncode or 1

    output = (proc.stdout or "").strip()
    if output and sys.stdout:
        print(output)
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="J.A.R.V.I.S. 2.0 standalone Windows desktop app launcher"
    )
    parser.add_argument(
        "--install-shortcuts",
        action="store_true",
        help="Create Desktop and Start Menu shortcuts for J.A.R.V.I.S. 2.0.",
    )
    parser.add_argument(
        "--test-only",
        action="store_true",
        help="Verify browser, static frontend, icon, helper, and jarvis.exe as JSON and exit.",
    )
    args = parser.parse_args(argv)

    if args.test_only:
        return run_test_only()
    if args.install_shortcuts:
        return install_shortcuts()
    return run_app()


if __name__ == "__main__":
    raise SystemExit(main())
