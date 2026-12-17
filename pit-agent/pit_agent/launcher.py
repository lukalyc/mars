"""Windows 11 helpers to open match folders and launch Desktop AdvantageScope."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import logging
import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

WPILIB_PUBLIC_ROOT = Path(r"C:\Users\Public\wpilib")


def _clean_configured_path(raw: str | None) -> Path | None:
    if not raw:
        return None
    cleaned = raw.strip().strip('"').strip("'").strip()
    if not cleaned:
        return None
    return Path(cleaned)


_ERROR_INSUFFICIENT_BUFFER = 122
_CREATE_UNICODE_ENVIRONMENT = 0x00000400


class _WTS_SESSION_INFOW(ctypes.Structure):
    _fields_ = [
        ("SessionId", wintypes.DWORD),
        ("pWinStationName", wintypes.LPWSTR),
        ("State", ctypes.c_int),
    ]


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


def _load_win32_libs() -> tuple[Any, Any, Any, Any]:
    """Load Win32 DLLs with ``use_last_error=True`` and strict 64-bit-safe signatures."""
    windll_factory = getattr(ctypes, "WinDLL")
    kernel32 = windll_factory("kernel32", use_last_error=True)
    wtsapi32 = windll_factory("wtsapi32", use_last_error=True)
    advapi32 = windll_factory("advapi32", use_last_error=True)
    userenv = windll_factory("userenv", use_last_error=True)

    kernel32.GetCurrentProcessId.argtypes = []
    kernel32.GetCurrentProcessId.restype = wintypes.DWORD
    kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    kernel32.ProcessIdToSessionId.restype = wintypes.BOOL
    kernel32.WTSGetActiveConsoleSessionId.argtypes = []
    kernel32.WTSGetActiveConsoleSessionId.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    wtsapi32.WTSEnumerateSessionsW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.POINTER(_WTS_SESSION_INFOW)),
        ctypes.POINTER(wintypes.DWORD),
    ]
    wtsapi32.WTSEnumerateSessionsW.restype = wintypes.BOOL
    wtsapi32.WTSFreeMemory.argtypes = [ctypes.c_void_p]
    wtsapi32.WTSFreeMemory.restype = None
    wtsapi32.WTSQueryUserToken.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    wtsapi32.WTSQueryUserToken.restype = wintypes.BOOL

    advapi32.DuplicateTokenEx.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi32.DuplicateTokenEx.restype = wintypes.BOOL
    advapi32.CreateProcessAsUserW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.BOOL,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.POINTER(_STARTUPINFOW),
        ctypes.POINTER(_PROCESS_INFORMATION),
    ]
    advapi32.CreateProcessAsUserW.restype = wintypes.BOOL

    userenv.CreateEnvironmentBlock.argtypes = [
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.BOOL,
    ]
    userenv.CreateEnvironmentBlock.restype = wintypes.BOOL
    userenv.DestroyEnvironmentBlock.argtypes = [ctypes.c_void_p]
    userenv.DestroyEnvironmentBlock.restype = wintypes.BOOL
    userenv.GetUserProfileDirectoryW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    userenv.GetUserProfileDirectoryW.restype = wintypes.BOOL

    return kernel32, wtsapi32, advapi32, userenv


def _active_session_user_profile_dir() -> Path | None:
    """Resolve the active interactive desktop user's profile directory when running in Session 0."""
    if platform.system() != "Windows":
        return None
    try:
        kernel32, wtsapi32, _advapi32, userenv = _load_win32_libs()
        session_id = _active_interactive_session_id()
        if session_id is None:
            return None
        user_token = wintypes.HANDLE()
        if not wtsapi32.WTSQueryUserToken(wintypes.DWORD(session_id), ctypes.byref(user_token)):
            return None
        try:
            size = wintypes.DWORD(512)
            buf = ctypes.create_unicode_buffer(int(size.value))
            if not userenv.GetUserProfileDirectoryW(user_token, buf, ctypes.byref(size)):
                if ctypes.get_last_error() == _ERROR_INSUFFICIENT_BUFFER and int(size.value) > 0:
                    buf = ctypes.create_unicode_buffer(int(size.value))
                    if not userenv.GetUserProfileDirectoryW(user_token, buf, ctypes.byref(size)):
                        return None
                else:
                    return None
            return Path(buf.value) if buf.value else None
        finally:
            if user_token:
                kernel32.CloseHandle(user_token)
    except Exception:
        return None


def find_advantagescope_executable(configured_path: str | None = None) -> Path | None:
    """Locate AdvantageScope Desktop executable on Windows 11 (or Linux/macOS)."""
    cfg = _clean_configured_path(configured_path)
    if cfg is not None:
        if cfg.is_file():
            return cfg
        if cfg.is_dir():
            exe_in_dir = cfg / "AdvantageScope.exe"
            if exe_in_dir.is_file():
                return exe_in_dir

    if platform.system() == "Windows":
        local_app = os.environ.get("LOCALAPPDATA", "")
        prog_files = os.environ.get("ProgramFiles", r"C:\Program Files")
        prog_files_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        candidates: list[Path] = []
        if local_app:
            candidates.append(Path(local_app) / "Programs" / "AdvantageScope" / "AdvantageScope.exe")
        candidates.extend([
            Path(prog_files) / "AdvantageScope" / "AdvantageScope.exe",
            Path(prog_files_x86) / "AdvantageScope" / "AdvantageScope.exe",
        ])
        if WPILIB_PUBLIC_ROOT.is_dir():
            year_dirs = sorted(
                (p for p in WPILIB_PUBLIC_ROOT.iterdir() if p.is_dir()),
                key=lambda p: p.name,
                reverse=True,
            )
            for year_dir in year_dirs:
                candidates.append(year_dir / "AdvantageScope" / "AdvantageScope.exe")

        # When Pit Agent runs as LocalSystem in Session 0, prioritize the active console
        # session user's profile before scanning C:\Users\* alphabetically.
        active_profile = _active_session_user_profile_dir()
        if active_profile is not None:
            candidates.extend([
                active_profile / "AppData" / "Local" / "Programs" / "AdvantageScope" / "AdvantageScope.exe",
                active_profile / "AppData" / "Local" / "AdvantageScope" / "AdvantageScope.exe",
            ])

        users_root = Path(r"C:\Users")
        if users_root.is_dir():
            skip_profiles = {"public", "default", "default user", "all users"}
            try:
                for user_dir in sorted(users_root.iterdir(), key=lambda p: p.name.lower()):
                    if not user_dir.is_dir() or user_dir.name.lower() in skip_profiles:
                        continue
                    candidates.append(
                        user_dir / "AppData" / "Local" / "Programs" / "AdvantageScope" / "AdvantageScope.exe"
                    )
                    candidates.append(
                        user_dir / "AppData" / "Local" / "AdvantageScope" / "AdvantageScope.exe"
                    )
            except OSError:
                pass

        for candidate in candidates:
            if candidate.is_file():
                return candidate

    which_hit = shutil.which("advantagescope") or shutil.which("AdvantageScope")
    return Path(which_hit) if which_hit else None


def _current_windows_session_id() -> int | None:
    if platform.system() != "Windows":
        return None
    try:
        kernel32, _wtsapi32, _advapi32, _userenv = _load_win32_libs()
        pid = kernel32.GetCurrentProcessId()
        sid = wintypes.DWORD(0)
        if kernel32.ProcessIdToSessionId(pid, ctypes.byref(sid)):
            return int(sid.value)
    except Exception:
        pass
    return None


def _active_interactive_session_id() -> int | None:
    """Return the active Windows console/RDP user session ID (never Session 0)."""
    if platform.system() != "Windows":
        return None
    kernel32, wtsapi32, _advapi32, _userenv = _load_win32_libs()
    console_sid = int(kernel32.WTSGetActiveConsoleSessionId())
    if console_sid not in (0, 0xFFFFFFFF):
        return console_sid

    p_info = ctypes.POINTER(_WTS_SESSION_INFOW)()
    count = wintypes.DWORD(0)
    if not wtsapi32.WTSEnumerateSessionsW(
        wintypes.HANDLE(0), 0, 1, ctypes.byref(p_info), ctypes.byref(count)
    ):
        return None
    try:
        for i in range(int(count.value)):
            sess = p_info[i]
            # 0 == WTSActive
            if sess.State == 0 and sess.SessionId != 0:
                return int(sess.SessionId)
    finally:
        wtsapi32.WTSFreeMemory(ctypes.cast(p_info, ctypes.c_void_p))
    return None


def _launch_in_active_user_session(
    exe: Path,
    args: list[str],
    cwd: Path | None = None,
) -> bool:
    """Spawn a GUI process in the logged-in desktop session when running in Session 0."""
    if platform.system() != "Windows":
        return False

    session_id = _active_interactive_session_id()
    if session_id is None:
        logger.warning("Cannot launch GUI %s from Session 0: no active user session found", exe)
        return False

    kernel32, wtsapi32, advapi32, userenv = _load_win32_libs()

    user_token = wintypes.HANDLE()
    primary_token = wintypes.HANDLE()
    env_block = ctypes.c_void_p()

    try:
        if not wtsapi32.WTSQueryUserToken(wintypes.DWORD(session_id), ctypes.byref(user_token)):
            err = ctypes.get_last_error()
            logger.warning("WTSQueryUserToken(session=%d) failed (winerr=%d)", session_id, err)
            return False

        # SecurityImpersonation = 2, TokenPrimary = 1, MAXIMUM_ALLOWED = 0x02000000
        if not advapi32.DuplicateTokenEx(
            user_token,
            0x02000000,
            None,
            2,
            1,
            ctypes.byref(primary_token),
        ):
            err = ctypes.get_last_error()
            logger.warning("DuplicateTokenEx failed (winerr=%d)", err)
            return False

        if not userenv.CreateEnvironmentBlock(ctypes.byref(env_block), primary_token, False):
            env_block = ctypes.c_void_p()

        startup = _STARTUPINFOW()
        startup.cb = ctypes.sizeof(_STARTUPINFOW)
        startup.lpDesktop = "winsta0\\default"
        proc_info = _PROCESS_INFORMATION()

        cmd_line = subprocess.list2cmdline([str(exe), *args])
        cmd_buf = ctypes.create_unicode_buffer(cmd_line)
        cwd_str = str(cwd) if cwd else str(exe.parent)

        ok = advapi32.CreateProcessAsUserW(
            primary_token,
            str(exe),
            cmd_buf,
            None,
            None,
            False,
            _CREATE_UNICODE_ENVIRONMENT,
            env_block,
            cwd_str,
            ctypes.byref(startup),
            ctypes.byref(proc_info),
        )
        if not ok:
            err = ctypes.get_last_error()
            logger.warning("CreateProcessAsUserW(%s) failed (winerr=%d)", exe, err)
            return False

        if proc_info.hThread:
            kernel32.CloseHandle(proc_info.hThread)
        if proc_info.hProcess:
            kernel32.CloseHandle(proc_info.hProcess)
        logger.info("Launched %s in interactive session %d", exe.name, session_id)
        return True
    finally:
        if env_block:
            userenv.DestroyEnvironmentBlock(env_block)
        if primary_token:
            kernel32.CloseHandle(primary_token)
        if user_token:
            kernel32.CloseHandle(user_token)


def open_folder_in_explorer(folder: Path) -> None:
    """Open a match folder in Windows Explorer (or OS default file browser)."""
    resolved = folder.resolve()
    if platform.system() == "Windows":
        if _current_windows_session_id() == 0:
            explorer_exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "explorer.exe"
            if not _launch_in_active_user_session(explorer_exe, [str(resolved)], cwd=resolved):
                logger.warning("Failed to open Explorer in active user session from Session 0 for %s", resolved)
            return
        os.startfile(str(resolved))  # type: ignore[attr-defined]
    elif platform.system() == "Darwin":
        subprocess.Popen(["open", str(resolved)])
    else:
        subprocess.Popen(["xdg-open", str(resolved)])


def open_wpilog_in_advantagescope(wpilog_path: Path, configured_exe: str | None = None) -> bool:
    """Launch Desktop AdvantageScope directly with the requested `.wpilog` or `.hoot` file."""
    exe = find_advantagescope_executable(configured_exe)
    resolved_log = wpilog_path.resolve()
    if exe is None:
        return False

    if platform.system() == "Windows":
        if _current_windows_session_id() == 0:
            return _launch_in_active_user_session(exe, [str(resolved_log)], cwd=resolved_log.parent)
        detached = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        )
        subprocess.Popen(
            [str(exe), str(resolved_log)],
            cwd=str(resolved_log.parent),
            creationflags=detached,
        )
        return True

    subprocess.Popen([str(exe), str(resolved_log)], cwd=str(resolved_log.parent))
    return True
