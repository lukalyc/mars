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

logger = logging.getLogger(__name__)

WPILIB_PUBLIC_ROOT = Path(r"C:\Users\Public\wpilib")


def _clean_configured_path(raw: str | None) -> Path | None:
    if not raw:
        return None
    cleaned = raw.strip().strip('"').strip("'").strip()
    if not cleaned:
        return None
    return Path(cleaned)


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

        # When Pit Agent runs as LocalSystem in Session 0, %LOCALAPPDATA% points to
        # System32\config\systemprofile, missing per-user AdvantageScope installs.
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
        kernel32 = ctypes.windll.kernel32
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
    kernel32 = ctypes.windll.kernel32
    console_sid = int(kernel32.WTSGetActiveConsoleSessionId())
    if console_sid not in (0, 0xFFFFFFFF):
        return console_sid

    class _WTS_SESSION_INFOW(ctypes.Structure):
        _fields_ = [
            ("SessionId", wintypes.DWORD),
            ("pWinStationName", wintypes.LPWSTR),
            ("State", ctypes.c_int),
        ]

    wtsapi32 = ctypes.windll.wtsapi32
    p_info = ctypes.POINTER(_WTS_SESSION_INFOW)()
    count = wintypes.DWORD(0)
    if not wtsapi32.WTSEnumerateSessionsW(0, 0, 1, ctypes.byref(p_info), ctypes.byref(count)):
        return None
    try:
        for i in range(int(count.value)):
            sess = p_info[i]
            # 0 == WTSActive
            if sess.State == 0 and sess.SessionId != 0:
                return int(sess.SessionId)
    finally:
        wtsapi32.WTSFreeMemory(p_info)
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

    kernel32 = ctypes.windll.kernel32
    wtsapi32 = ctypes.windll.wtsapi32
    advapi32 = ctypes.windll.advapi32
    userenv = ctypes.windll.userenv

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

    user_token = wintypes.HANDLE()
    primary_token = wintypes.HANDLE()
    env_block = ctypes.c_void_p()

    try:
        if not wtsapi32.WTSQueryUserToken(wintypes.DWORD(session_id), ctypes.byref(user_token)):
            err = kernel32.GetLastError()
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
            err = kernel32.GetLastError()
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

        # CREATE_UNICODE_ENVIRONMENT (0x400) | CREATE_NEW_CONSOLE (0x10)
        creation_flags = 0x00000400 | 0x00000010
        ok = advapi32.CreateProcessAsUserW(
            primary_token,
            None,
            cmd_buf,
            None,
            None,
            False,
            creation_flags,
            env_block,
            cwd_str,
            ctypes.byref(startup),
            ctypes.byref(proc_info),
        )
        if not ok:
            err = kernel32.GetLastError()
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
            if _launch_in_active_user_session(Path("explorer.exe"), [str(resolved)], cwd=resolved):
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
