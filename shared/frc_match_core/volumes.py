"""Cross-platform volume discovery and safe-eject helpers for Windows 11 & Linux."""

from __future__ import annotations

import ctypes
import logging
import os
import platform
import string
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)


def list_candidate_volume_roots(
    extra_dirs: list[str] | None = None,
    *,
    scan_system_drives: bool = True,
) -> list[Path]:
    """Enumerate mounted drive roots (Windows D:..Z: or Linux/macOS media) plus extra directories."""
    roots: list[Path] = []
    seen: set[str] = set()

    def _add(candidate: Path) -> None:
        try:
            key = str(candidate.resolve()).lower() if platform.system() == "Windows" else str(candidate.resolve())
        except OSError:
            key = str(candidate)
        if key not in seen:
            seen.add(key)
            roots.append(candidate)

    if scan_system_drives:
        sys_name = platform.system()
        if sys_name == "Windows":
            try:
                bitmask = ctypes.windll.kernel32.GetLogicalDrives()  # type: ignore[attr-defined]
                for idx, letter in enumerate(string.ascii_uppercase):
                    if idx < 3:
                        # Skip A:, B:, C: system OS volume
                        continue
                    if bitmask & (1 << idx):
                        drive_path = Path(f"{letter}:\\")
                        try:
                            if drive_path.exists():
                                _add(drive_path)
                        except OSError:
                            continue
            except Exception as exc:
                logger.debug("Windows GetLogicalDrives failed: %s", exc)
        else:
            base_dirs = (
                (Path("/Volumes"),)
                if sys_name == "Darwin"
                else (Path("/mnt"), Path("/media"), Path("/run/media"))
            )
            for base in base_dirs:
                try:
                    if not base.is_dir():
                        continue
                    for child in sorted(base.iterdir()):
                        if not child.is_dir():
                            continue
                        _add(child)
                        if sys_name != "Darwin":
                            try:
                                for grandchild in sorted(child.iterdir()):
                                    if grandchild.is_dir():
                                        _add(grandchild)
                            except OSError:
                                continue
                except OSError:
                    continue

    for extra in extra_dirs or []:
        if not extra:
            continue
        p = Path(extra)
        try:
            if p.exists():
                _add(p)
        except OSError:
            continue

    return roots


def eject_volume(mount_path: Path) -> tuple[bool, str]:
    """Flush and safely eject a mounted Shuttle SSD on Linux or Windows 11."""
    sys_name = platform.system()
    if sys_name == "Linux":
        try:
            os.sync()
            res = subprocess.run(
                ["umount", str(mount_path)],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            if res.returncode == 0:
                return True, "unmounted"
            return False, (res.stderr or res.stdout or f"umount exit {res.returncode}").strip()
        except Exception as exc:
            return False, str(exc)

    if sys_name == "Windows":
        # Only invoke Shell eject on actual drive roots (D:\ .. Z:\); local test dirs return immediately.
        parts = mount_path.parts
        is_drive_root = (
            len(parts) == 1
            and len(parts[0]) >= 2
            and parts[0][1] == ":"
            and parts[0][0].upper() in string.ascii_uppercase[3:]
        )
        if not is_drive_root:
            return True, "local-directory"

        drive_letter = f"{parts[0][0].upper()}:"
        ps_cmd = (
            f"$drive = '{drive_letter}'; "
            "$shell = New-Object -ComObject Shell.Application; "
            "$item = $shell.Namespace(17).ParseName($drive); "
            "if ($null -eq $item) { exit 2 }; "
            "$item.InvokeVerb('Eject'); "
            "Start-Sleep -Milliseconds 500"
        )
        try:
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
            if proc.returncode == 0:
                return True, f"ejected {drive_letter}"
            detail = (proc.stderr or proc.stdout or f"powershell exit {proc.returncode}").strip()
            return False, detail
        except Exception as exc:
            return False, str(exc)

    if sys_name == "Darwin":
        try:
            res = subprocess.run(
                ["diskutil", "eject", str(mount_path)],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            return res.returncode == 0, (res.stderr or res.stdout or "eject").strip()
        except Exception as exc:
            return False, str(exc)

    return True, "noop"
