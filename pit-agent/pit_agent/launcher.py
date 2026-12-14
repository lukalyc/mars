"""Windows 11 helpers to open match folders and launch Desktop AdvantageScope."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from pathlib import Path

WPILIB_PUBLIC_ROOT = Path(r"C:\Users\Public\wpilib")


def find_advantagescope_executable(configured_path: str | None = None) -> Path | None:
    """Locate AdvantageScope Desktop executable on Windows 11 (or Linux/macOS)."""
    if configured_path:
        p = Path(configured_path)
        if p.is_file():
            return p

    if platform.system() == "Windows":
        local_app = os.environ.get("LOCALAPPDATA", "")
        prog_files = os.environ.get("ProgramFiles", r"C:\Program Files")
        prog_files_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        candidates = [
            Path(local_app) / "Programs" / "AdvantageScope" / "AdvantageScope.exe",
            Path(prog_files) / "AdvantageScope" / "AdvantageScope.exe",
            Path(prog_files_x86) / "AdvantageScope" / "AdvantageScope.exe",
        ]
        if WPILIB_PUBLIC_ROOT.is_dir():
            year_dirs = sorted(
                (p for p in WPILIB_PUBLIC_ROOT.iterdir() if p.is_dir()),
                key=lambda p: p.name,
                reverse=True,
            )
            for year_dir in year_dirs:
                candidates.append(year_dir / "AdvantageScope" / "AdvantageScope.exe")
        for candidate in candidates:
            if candidate.is_file():
                return candidate

    which_hit = shutil.which("advantagescope") or shutil.which("AdvantageScope")
    return Path(which_hit) if which_hit else None


def open_folder_in_explorer(folder: Path) -> None:
    """Open a match folder in Windows Explorer (or OS default file browser)."""
    resolved = folder.resolve()
    if platform.system() == "Windows":
        os.startfile(str(resolved))  # type: ignore[attr-defined]
    elif platform.system() == "Darwin":
        subprocess.Popen(["open", str(resolved)])
    else:
        subprocess.Popen(["xdg-open", str(resolved)])


def open_wpilog_in_advantagescope(wpilog_path: Path, configured_exe: str | None = None) -> bool:
    """Launch Desktop AdvantageScope directly with the requested `.wpilog` file."""
    exe = find_advantagescope_executable(configured_exe)
    if exe is not None:
        subprocess.Popen([str(exe), str(wpilog_path.resolve())])
        return True
    if platform.system() == "Windows":
        os.startfile(str(wpilog_path.resolve()))  # type: ignore[attr-defined]
        return True
    return False
