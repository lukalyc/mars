"""Windows 11 helpers to open match folders and launch Desktop AdvantageScope."""

from __future__ import annotations

import ctypes
import logging
import os
import platform
import shutil
import subprocess
from pathlib import Path

from frc_match_core.win_session import (
    _CREATE_UNICODE_ENVIRONMENT,
    _ERROR_INSUFFICIENT_BUFFER,
    _PROCESS_INFORMATION,
    _STARTUPINFOW,
    _WTS_SESSION_INFOW,
    launch_detached_gui,
)
from frc_match_core.win_session import (
    active_interactive_session_id as _active_interactive_session_id,
)
from frc_match_core.win_session import (
    active_session_user_profile_dir as _active_session_user_profile_dir,
)
from frc_match_core.win_session import (
    current_windows_session_id as _current_windows_session_id,
)
from frc_match_core.win_session import (
    launch_in_active_user_session as _launch_in_active_user_session,
)
from frc_match_core.win_session import (
    load_win32_libs as _load_win32_libs,
)

__all__ = [
    "WPILIB_PUBLIC_ROOT",
    "_CREATE_UNICODE_ENVIRONMENT",
    "_ERROR_INSUFFICIENT_BUFFER",
    "_PROCESS_INFORMATION",
    "_STARTUPINFOW",
    "_WTS_SESSION_INFOW",
    "_active_interactive_session_id",
    "_active_session_user_profile_dir",
    "_current_windows_session_id",
    "_launch_in_active_user_session",
    "_load_win32_libs",
    "ctypes",
    "find_advantagescope_executable",
    "find_doglog_studio_executable",
    "open_folder_in_explorer",
    "open_wpilog_in_advantagescope",
    "open_wpilog_in_doglog_studio",
    "platform",
]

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
    """Launch Desktop AdvantageScope directly with the requested robot/DS `.wpilog`, `.wpilogxz`, or `.hoot` file."""
    exe = find_advantagescope_executable(configured_exe)
    resolved_log = wpilog_path.resolve()
    if exe is None:
        return False

    return launch_detached_gui(exe, [str(resolved_log)], cwd=resolved_log.parent)


def find_doglog_studio_executable(configured_path: str | None = None) -> Path | None:
    """Locate DogLog Studio Desktop executable on Windows 11 (or Linux/macOS)."""
    exe_names = ("DogLog Studio.exe", "doglog-studio.exe", "doglog-studio", "doglog")
    cfg = _clean_configured_path(configured_path)
    if cfg is not None:
        if cfg.is_file():
            return cfg
        if cfg.is_dir():
            for name in exe_names:
                exe_in_dir = cfg / name
                if exe_in_dir.is_file():
                    return exe_in_dir

    if platform.system() == "Windows":
        local_app = os.environ.get("LOCALAPPDATA", "")
        prog_files = os.environ.get("ProgramFiles", r"C:\Program Files")
        prog_files_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        candidates: list[Path] = []
        if local_app:
            candidates.extend([
                Path(local_app) / "DogLog Studio" / "DogLog Studio.exe",
                Path(local_app) / "Programs" / "DogLog Studio" / "DogLog Studio.exe",
            ])
        candidates.extend([
            Path(prog_files) / "DogLog Studio" / "DogLog Studio.exe",
            Path(prog_files_x86) / "DogLog Studio" / "DogLog Studio.exe",
        ])

        active_profile = _active_session_user_profile_dir()
        if active_profile is not None:
            candidates.extend([
                active_profile / "AppData" / "Local" / "DogLog Studio" / "DogLog Studio.exe",
                active_profile / "AppData" / "Local" / "Programs" / "DogLog Studio" / "DogLog Studio.exe",
            ])

        users_root = Path(r"C:\Users")
        if users_root.is_dir():
            skip_profiles = {"public", "default", "default user", "all users"}
            try:
                for user_dir in sorted(users_root.iterdir(), key=lambda p: p.name.lower()):
                    if not user_dir.is_dir() or user_dir.name.lower() in skip_profiles:
                        continue
                    candidates.append(
                        user_dir / "AppData" / "Local" / "DogLog Studio" / "DogLog Studio.exe"
                    )
                    candidates.append(
                        user_dir / "AppData" / "Local" / "Programs" / "DogLog Studio" / "DogLog Studio.exe"
                    )
            except OSError:
                pass

        for candidate in candidates:
            if candidate.is_file():
                return candidate

    which_hit = shutil.which("doglog-studio") or shutil.which("doglog")
    return Path(which_hit) if which_hit else None


def open_wpilog_in_doglog_studio(wpilog_path: Path, configured_exe: str | None = None) -> bool:
    """Launch Desktop DogLog Studio directly with the requested robot or DS `.wpilog`/`.wpilogxz` file."""
    exe = find_doglog_studio_executable(configured_exe)
    resolved_log = wpilog_path.resolve()
    if exe is None:
        return False

    return launch_detached_gui(exe, [str(resolved_log)], cwd=resolved_log.parent)
