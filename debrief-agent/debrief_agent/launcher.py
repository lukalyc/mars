"""Windows/cross-platform launcher for the lightweight Video Browser window.

Opens ONLY the root Video Browser interface (`http://127.0.0.1:<port>/`) on Cart
disconnect. Never auto-loads a match or video and never touches AdvantageScope.
"""

from __future__ import annotations

import logging
import os
import platform
import shutil
from pathlib import Path
from urllib.parse import urlsplit

from frc_match_core.win_session import active_session_user_profile_dir, launch_detached_gui

logger = logging.getLogger(__name__)


def normalize_root_browser_url(url: str) -> str:
    """Normalize a local Video Browser URL to its root path (`/`) without query/fragment."""
    parsed = urlsplit(url.strip())
    scheme = parsed.scheme or "http"
    netloc = parsed.netloc or "127.0.0.1:8095"
    return f"{scheme}://{netloc}/"


def find_browser_executable(configured_path: str | None = None) -> Path | None:
    """Locate Microsoft Edge or Google Chrome/Chromium for app-mode launch."""
    if configured_path:
        cfg = Path(configured_path.strip().strip('"').strip("'"))
        if cfg.is_file():
            return cfg

    if platform.system() == "Windows":
        pf_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        local_app = os.environ.get("LOCALAPPDATA", "")

        candidates: list[Path] = [
            Path(pf_x86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(pf_x86) / "Google" / "Chrome" / "Application" / "chrome.exe",
        ]
        if local_app:
            candidates.append(Path(local_app) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
            candidates.append(Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe")

        active_profile = active_session_user_profile_dir()
        if active_profile is not None:
            candidates.append(
                active_profile / "AppData" / "Local" / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            )
            candidates.append(
                active_profile / "AppData" / "Local" / "Google" / "Chrome" / "Application" / "chrome.exe"
            )

        for candidate in candidates:
            if candidate.is_file():
                return candidate

    for name in ("msedge", "microsoft-edge", "google-chrome", "chromium", "chromium-browser"):
        hit = shutil.which(name)
        if hit:
            return Path(hit)
    return None


def resolve_browser_user_data_dir() -> Path | None:
    """Return a stable single-app Edge/Chrome profile dir for the interactive user."""
    if platform.system() != "Windows":
        return None
    active_profile = active_session_user_profile_dir()
    if active_profile is not None:
        return active_profile / "AppData" / "Local" / "Team118" / "DebriefBrowser"
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        return Path(local_app) / "Team118" / "DebriefBrowser"
    return None


def open_video_browser(
    base_url: str,
    *,
    configured_exe: str | None = None,
    user_data_dir: Path | None = None,
) -> bool:
    """Launch or focus the standalone Video Browser window at root `/` without auto-loading media."""
    exe = find_browser_executable(configured_exe)
    if exe is None:
        logger.warning("No Edge/Chrome executable found to auto-open Video Browser")
        return False

    root_url = normalize_root_browser_url(base_url)
    args = [
        f"--app={root_url}",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    profile_dir = user_data_dir or resolve_browser_user_data_dir()
    if profile_dir is not None:
        try:
            profile_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        args.append(f"--user-data-dir={profile_dir}")

    return launch_detached_gui(exe, args, cwd=exe.parent)
